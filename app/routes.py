"""HTTP routes: login, upload (simple + chunked), files, admin."""
import base64
import io
import os
import time

import qrcode
from flask import (abort, current_app, flash, jsonify, redirect,
                   render_template, request, send_file, session, url_for)
from werkzeug.utils import secure_filename

import auth
import files as files_module
import uploads


def _config():
    return current_app.extensions["app_config"]


def _store():
    return current_app.extensions["state_store"]


def _finalize_kwargs():
    config = _config()
    return {
        "upload_root": config.upload_dir,
        "folders": config.folders,
        "store": _store(),
        "log_path": config.log_path,
        "quota_bytes": current_app.config["UPLOAD_QUOTA_BYTES"],
        "log_max_bytes": config.log_max_bytes,
        "log_backups": config.log_backups,
    }


def _human_size(size):
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "B" \
                else f"{value:.1f} {unit}"
        value /= 1024


def register_routes(app, config, store, bcrypt,
                    bootstrap_password_hash):
    login_required = auth.login_required(store)

    def effective_password_hash():
        """Stored (UI-changed) hash wins over the env bootstrap.

        Looked up per request so a password change takes effect
        immediately in every gunicorn worker, no restart needed.
        """
        return store.get_admin_password_hash() \
            or bootstrap_password_hash

    @app.route("/")
    @login_required
    def index():
        return render_template(
            "upload.html", ip=config.host_ip,
            max_upload_bytes=current_app.config["MAX_UPLOAD_BYTES"],
            chunk_size=config.chunk_size_bytes)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if auth.is_authenticated(store):
            return redirect(url_for("index"))
        if request.method == "POST":
            ip = request.remote_addr or "unknown"
            now = time.time()
            if store.locked_until(ip, now) > now:
                return render_template(
                    "frig-off.html",
                    error="Too many wrong passwords, frig off"), 429
            password = request.form.get("password", "")
            if auth.verify_password(
                    bcrypt, effective_password_hash(), password):
                store.clear_login_state(ip)
                auth.start_session(store, now)
                return redirect(url_for("index"))
            if store.record_failure(
                    ip, now, auth.MAX_LOGIN_ATTEMPTS,
                    auth.LOCKOUT_SECONDS, auth.LOCKOUT_SECONDS):
                return render_template(
                    "frig-off.html",
                    error="Too many wrong passwords, frig off"), 429
            return render_template("login.html", error="Invalid password.")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])  # POST only (M1)
    @login_required
    def logout():
        auth.end_session(store)  # captured cookies die here (H3)
        return redirect(url_for("login"))

    @app.route("/admin")
    @login_required
    def get_admin_page():
        url = auth.public_url(config.host_ip, config.app_port,
                              request.host)
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        qr.add_data(url)
        qr.make(fit=True)
        buffer = io.BytesIO()  # in memory, no file in static/ (H1)
        qr.make_image(fill_color="black", back_color="white").save(
            buffer, format="PNG")
        qr_data_uri = "data:image/png;base64," + base64.b64encode(
            buffer.getvalue()).decode("ascii")
        return render_template(
            "admin.html", url=url, qr_code=qr_data_uri,
            fingerprint=auth.cert_fingerprint(config.tls_cert),
            password_changed=store.get_admin_password_hash()
            is not None)

    @app.route("/admin/change-password", methods=["POST"])
    @login_required
    def change_password():
        ip = request.remote_addr or "unknown"
        now = time.time()
        if store.locked_until(ip, now) > now:
            return render_template(
                "frig-off.html",
                error="Too many wrong passwords, frig off"), 429
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        # Wrong-current attempts count toward the same per-IP
        # lockout as failed logins: a stolen session must not become
        # an unlimited password-guessing oracle.
        if not auth.verify_password(
                bcrypt, effective_password_hash(), current):
            current_app.logger.warning(
                "Password change with wrong current password "
                "from %s", ip)
            if store.record_failure(
                    ip, now, auth.MAX_LOGIN_ATTEMPTS,
                    auth.LOCKOUT_SECONDS, auth.LOCKOUT_SECONDS):
                return render_template(
                    "frig-off.html",
                    error="Too many wrong passwords, frig off"), 429
            flash("Current password is incorrect.", "error")
            return redirect(url_for("get_admin_page"))
        problem = auth.new_password_problem(current, new, confirm)
        if problem:
            flash(problem, "error")
            return redirect(url_for("get_admin_page"))
        was_changed_before = \
            store.get_admin_password_hash() is not None
        store.set_admin_password_hash(
            bcrypt.generate_password_hash(new).decode("utf-8"), now)
        store.delete_other_sessions(session.get("sid"))
        store.clear_login_state(ip)
        deleted, legacy_may_remain = \
            auth.delete_initial_password_files(config.state_db)
        current_app.logger.info(
            "Admin password changed from %s; other sessions "
            "invalidated.", ip)
        message = ("Password changed. Other sessions have been "
                   "signed out. The ADMIN_PASSWORD environment "
                   "variable no longer applies.")
        if deleted:
            message += (" The initial password file was deleted "
                        "automatically.")
        elif legacy_may_remain and not was_changed_before:
            message += (" If /root/INITIAL_ADMIN_PASSWORD still "
                        "exists from install time, delete it: "
                        "sudo rm /root/INITIAL_ADMIN_PASSWORD "
                        "(the installer also removes it on the "
                        "next upgrade).")
        flash(message, "success")
        return redirect(url_for("get_admin_page"))

    # --- browse / download / delete ------------------------------------
    @app.route("/files")
    @login_required
    def list_files_page():
        category = request.args.get("category") or None
        if category is not None and category not in config.folders:
            abort(404)
        files_module.sync_index(config.upload_dir, config.folders, store)
        categories = files_module.list_categories(
            config.upload_dir, config.folders)
        for entry in categories:
            entry["size_display"] = _human_size(entry["size"])
        entries = files_module.list_files(
            config.upload_dir, config.folders, store, category)
        for entry in entries:
            entry["size_display"] = _human_size(entry["size"])
        return render_template(
            "files.html", categories=categories, files=entries,
            selected_category=category,
            total_size_display=_human_size(
                sum(entry["size"] for entry in categories)))

    @app.route("/files/download/<path:rel_path>")
    @login_required
    def download_file(rel_path):
        path = files_module.resolve_upload_path(
            config.upload_dir, rel_path, config.folders)
        if path is None:
            abort(404)
        # Always an attachment with a neutral type: uploaded HTML/SVG
        # must never render inline from this origin.
        return send_file(
            path, as_attachment=True,
            download_name=os.path.basename(path),
            mimetype="application/octet-stream")

    @app.route("/files/delete", methods=["POST"])
    @login_required
    def delete_file():
        rel_path = request.form.get("rel_path", "")
        if not files_module.delete_file(
                config.upload_dir, rel_path, config.folders, store):
            abort(404)
        flash(f"Deleted {rel_path}.", "success")
        category = rel_path.split("/", 1)[0]
        return redirect(url_for("list_files_page", category=category))

    # --- simple (no-JS) upload ------------------------------------------
    @app.route("/upload", methods=["POST"])
    @login_required
    def upload_file():
        if "files" not in request.files:
            return "No file part", 400
        selected = [f for f in request.files.getlist("files")
                    if f.filename != ""]
        if not selected:
            return "No files selected", 400
        if len(selected) > current_app.config["MAX_UPLOAD_FILES"]:
            return (f"Too many files: at most "
                    f"{current_app.config['MAX_UPLOAD_FILES']} "
                    f"per request.", 400)

        uploaded, duplicates, errors = [], [], []
        quota_hit = False
        for file in selected:
            filename = secure_filename(file.filename)
            if not filename:  # e.g. "..." sanitizes to empty (M2)
                errors.append((file.filename, "invalid filename"))
                continue
            try:
                result = uploads.finalize_stream(
                    file.stream, filename, **_finalize_kwargs())
            except uploads.QuotaExceeded:
                quota_hit = True
                errors.append((file.filename, "Upload quota exceeded."))
                continue
            except Exception as exc:  # per-file report, no bare 500
                errors.append(
                    (file.filename, str(exc) or exc.__class__.__name__))
                continue
            if result.status == "duplicate":
                duplicates.append((filename, result.rel_path))
            else:
                uploaded.append(os.path.basename(result.rel_path))

        if not errors:
            if uploaded:
                flash("Files uploaded successfully!", "success")
            for filename, rel_path in duplicates:
                flash(f"Already backed up: {filename} "
                      f"(stored as {rel_path}).", "duplicate")
            return redirect(url_for("index"))
        if quota_hit and not uploaded and not duplicates:
            return "Upload quota exceeded.", 413
        status = 207 if (uploaded or duplicates) else 400
        return render_template(
            "upload.html", ip=config.host_ip,
            max_upload_bytes=current_app.config["MAX_UPLOAD_BYTES"],
            chunk_size=config.chunk_size_bytes,
            uploaded=uploaded, duplicates=duplicates,
            errors=errors), status

    # --- chunked upload API (vanilla JS) ---------------------------------
    def _chunk_error(exc):
        return jsonify(error=str(exc)), exc.status

    @app.route("/upload/chunked/init", methods=["POST"])
    @login_required
    def chunked_init():
        payload = request.get_json(silent=True) or {}
        filename = secure_filename(str(payload.get("filename", "")))
        if not filename:
            return jsonify(error="Invalid filename."), 400
        try:
            record = uploads.create_chunk_upload(
                store, config.chunk_dir, session.get("sid"), filename,
                payload.get("size"), config.chunk_size_bytes,
                current_app.config["MAX_UPLOAD_BYTES"],
                config.chunk_ttl_seconds)
        except uploads.ChunkError as exc:
            return _chunk_error(exc)
        return jsonify(
            upload_id=record.upload_id, filename=record.filename,
            chunk_size=record.chunk_size,
            total_chunks=record.total_chunks,
            total_size=record.total_size), 201

    @app.route("/upload/chunked/<upload_id>/chunk/<int:index>",
               methods=["POST"])
    @login_required
    def chunked_chunk(upload_id, index):
        try:
            received, total = uploads.save_chunk(
                store, config.chunk_dir, upload_id, session.get("sid"),
                index, request.stream)
        except uploads.ChunkError as exc:
            return _chunk_error(exc)
        return jsonify(received_bytes=received, total_size=total)

    @app.route("/upload/chunked/<upload_id>/complete", methods=["POST"])
    @login_required
    def chunked_complete(upload_id):
        try:
            finalize_kwargs = _finalize_kwargs()
            finalize_kwargs.pop("store")
            result = uploads.complete_chunk_upload(
                store, config.chunk_dir, upload_id, session.get("sid"),
                **finalize_kwargs)
        except uploads.QuotaExceeded:
            return jsonify(error="Upload quota exceeded."), 413
        except uploads.ChunkError as exc:
            return _chunk_error(exc)
        message = ("Already backed up." if result.status == "duplicate"
                   else "Uploaded.")
        return jsonify(
            status=result.status, filename=result.filename,
            rel_path=result.rel_path, size=result.size,
            message=message)

    @app.route("/upload/chunked/<upload_id>/abort", methods=["POST"])
    @login_required
    def chunked_abort(upload_id):
        try:
            uploads.abort_chunk_upload(
                store, config.chunk_dir, upload_id, session.get("sid"))
        except uploads.ChunkError as exc:
            return _chunk_error(exc)
        return jsonify(status="aborted")
