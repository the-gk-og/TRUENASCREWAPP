"""
app.py
======
ShowWise — Flask application factory.
"""
# First, before anything reads the clock: run on the venue's timezone (see venue_time.py)
from venue_time import use_venue_timezone
use_venue_timezone()

from flask import Flask, render_template, request
import os
import atexit
from datetime import datetime, timedelta
import secrets

from werkzeug.middleware.proxy_fix import ProxyFix

from config import get_config
from extensions import db, login_manager, mail, oauth
from routes import register_blueprints
from services.email_service import init_email_service


def create_app(config_name: str | None = None):
    """Application factory."""
    app = Flask(__name__, static_folder='static', static_url_path='/static')

    # Load config
    if config_name:
        from config import config_map
        app.config.from_object(config_map.get(config_name, get_config()))
    else:
        app.config.from_object(get_config())

    # Refuse to run with a missing/placeholder signing key (forged session cookies = full takeover)
    if app.config.get('SECRET_KEY') in (None, '', 'your-secret-key-change-this'):
        if app.config.get('TESTING') or app.config.get('DEBUG'):
            app.config['SECRET_KEY'] = secrets.token_hex(32)
        else:
            raise RuntimeError('SECRET_KEY is not set. Set a long random SECRET_KEY environment variable.')

    # Trust proxy headers (Cloudflare / nginx / tunnels)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

    from services.security import init_security
    init_security(app)

    # Support login for the ShowWise backend. Off (every /support/* route 404s) unless both
    # SUPPORT_PUBLIC_KEY and SUPPORT_INSTANCE_ID are set. Must be registered before our own before_request hooks.
    from support_access import init_support_access, load_support_user
    init_support_access(app)

    # Initialise extensions
    db.init_app(app)
    login_manager.init_app(app)
    mail.init_app(app)
    init_email_service(app, mail)

    # --- NEW: Authlib OAuth (Google PKCE) ---
    oauth.init_app(app)
    oauth.register(
        name="google",
        client_id=app.config["GOOGLE_CLIENT_ID"],
        client_secret=app.config["GOOGLE_CLIENT_SECRET"],
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={
            "scope": "openid email profile",
            "code_challenge_method": "S256",
        },
    )
    # ----------------------------------------

    # User loader
    from models import User
    @login_manager.user_loader
    def load_user(user_id):
        support_user = load_support_user(user_id)  # virtual support account, never stored in the DB
        if support_user is not None:
            return support_user
        if not str(user_id).isdigit():
            return None  # e.g. a stale "support:..." id after the session expired
        return User.query.get(int(user_id))

    # Markdown filter — {{ text|md }} renders sanitised HTML
    from services.markdown_service import render_markdown
    app.jinja_env.filters['md'] = render_markdown

    # {{ note.created_by|person }} - turn a stored username into the person's display name
    from services.user_names import name_for
    app.jinja_env.filters['person'] = name_for
    from services.event_times import when_text as _when_text
    app.jinja_env.filters['event_when'] = _when_text

    # Every static URL carries a fingerprint of the file's contents (?v=…), so after a deploy
    # browsers and the service worker fetch the new CSS/JS at once instead of serving a stale copy.
    # Fingerprints are cached per process (a deploy restarts it); in debug they follow edits.
    _fingerprints = {}

    def static_version(filename):
        path = os.path.join(app.static_folder, filename)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return None
        hit = _fingerprints.get(path)
        if hit and (not app.debug or hit[0] == mtime):
            return hit[1]
        import hashlib
        with open(path, 'rb') as f:
            v = hashlib.sha1(f.read()).hexdigest()[:10]
        _fingerprints[path] = (mtime, v)
        return v

    @app.url_defaults
    def _fingerprint_static(endpoint, values):
        if endpoint == 'static' and 'filename' in values and 'v' not in values:
            v = static_version(values['filename'])
            if v:
                values['v'] = v

    @app.after_request
    def _cache_fingerprinted_static(resp):
        # A fingerprinted URL never changes content (a new version gets a new ?v=), so browsers
        # can keep it for a year instead of re-checking it on every page load.
        if request.path.startswith('/static/') and resp.status_code == 200:
            v = request.args.get('v')
            if v and v == static_version(request.path[len('/static/'):]):
                resp.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
        return resp

    # Context processor
    @app.context_processor
    def inject_globals():
        from models import User as _User
        def get_user_by_username(username):
            return _User.query.filter_by(username=username).first()
        def gear_quarantined():
            """Items waiting in quarantine, for the badge on the Equipment nav link."""
            try:
                from models import UnitQuarantine
                return UnitQuarantine.query.filter(UnitQuarantine.released_at.is_(None)).count()
            except Exception:
                return 0
        def asset(filename):
            """Static URL with a fingerprint of the file (see static_version below)."""
            from flask import url_for
            return url_for('static', filename=filename)
        return dict(
            get_user_by_username=get_user_by_username,
            gear_quarantined=gear_quarantined,
            asset=asset,
            app=app,
            ORG_SLUG=app.config.get('ORGANIZATION_SLUG', ''),
        )

    # Kill switch & error handlers
    @app.before_request
    def check_service_status():
        if request.path.startswith('/static'):
            return
        try:
            from backend_integration import get_backend_client
            backend = get_backend_client()
            if backend:
                enabled, reason = backend.check_kill_switch()
                if enabled:
                    return render_template('suspended.html', reason=reason), 503
        except Exception:
            pass

    @app.errorhandler(404)
    def not_found(e):
        return render_template('404.html') if os.path.exists('templates/404.html') else 'Not Found', 404

    @app.errorhandler(500)
    def server_error(e):
        return render_template('500.html') if os.path.exists('templates/500.html') else 'Server Error', 500

    # Ensure upload dirs exist
    for sub in ('', 'users', 'stageplans', 'picklists', 'documents'):
        os.makedirs(os.path.join(app.config['UPLOAD_FOLDER'], sub), exist_ok=True)
    os.makedirs('backups', exist_ok=True)

    # Register all blueprints (OAuth now ready)
    register_blueprints(app)

    # Create/upgrade tables and columns (versioned, see schema_migrations.py)
    ensure_schema(app)

    if not app.testing:
        try:
            _start_shift_reminders(app)
        except Exception as exc:
            print(f"⚠️  Shift reminders not started: {exc}")

    # Backend client
    with app.app_context():
        try:
            from backend_integration import init_backend_client
            backend = init_backend_client(app)
            if backend:
                backend.log_info('Application starting', 'system', {'version': '1.0.0'})
                org_config = backend.get_organization()
                if org_config:
                    app.config['ORG_NAME']      = org_config.get('name')
                    app.config['ORG_LOGO']      = org_config.get('logo')
                    app.config['PRIMARY_COLOR'] = org_config.get('primary_color')
                    print(f"✓ Loaded config for: {org_config.get('name')}")
                _start_heartbeat(app, backend)
        except Exception as exc:
            print(f"⚠️  Backend init error: {exc}")

        # Rocket.Chat
        try:
            from rocketchat_client import init_rocketchat
            rc = init_rocketchat()
            if rc.is_connected():
                print(f"✓ Connected to Rocket.Chat at {rc.server_url}")
        except Exception:
            pass

    return app


def ensure_schema(app):
    """
    Bring the database up to the current schema (see schema_migrations.py). Idempotent and cheap
    when nothing is pending. The Docker image also runs it once before gunicorn starts, and that
    run fails the start if an upgrade fails; here a failure is logged so a dev server still comes up.
    """
    from schema_migrations import upgrade_app
    try:
        upgrade_app(app)
    except Exception as exc:
        db.session.rollback()
        print(f"⚠️  Schema upgrade failed: {exc}")


def _start_shift_reminders(app):
    """Once an hour, email people whose shift starts in the next 24 hours (admins can turn it off)."""
    from apscheduler.schedulers.background import BackgroundScheduler

    def run():
        with app.app_context():
            try:
                from services.shift_reminders import send_due_shift_reminders
                n = send_due_shift_reminders()
                if n:
                    print(f"✓ Sent {n} shift reminder{'s' if n != 1 else ''}")
            except Exception as exc:
                db.session.rollback()
                print(f"⚠️  Shift reminders failed: {exc}")

    scheduler = BackgroundScheduler()
    scheduler.add_job(run, 'interval', hours=1, next_run_time=datetime.now() + timedelta(minutes=2))
    scheduler.start()
    atexit.register(lambda: scheduler.shutdown(wait=False))


def _start_heartbeat(app, backend):
    from apscheduler.schedulers.background import BackgroundScheduler

    def send_heartbeat():
        with app.app_context():
            from models import User, Event
            try:
                metadata = {
                    'users':        User.query.count(),
                    'events':       Event.query.count(),
                    'organization': os.getenv('ORGANIZATION_SLUG', 'Unknown'),
                }
            except Exception:
                metadata = {}
            backend.send_heartbeat('online', metadata)

    scheduler = BackgroundScheduler()
    scheduler.add_job(send_heartbeat, 'interval', minutes=5)
    scheduler.start()
    atexit.register(lambda: scheduler.shutdown())
    print("✓ Uptime tracking enabled")


def init_db(app):
    """Create tables and default admin if missing."""
    from models import User
    from werkzeug.security import generate_password_hash
    import string, secrets as _secrets

    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username='admin').first():
            chars    = string.ascii_letters + string.digits + string.punctuation
            safe     = ''.join(c for c in chars if c not in 'l1LO0|`~')
            password = ''.join(_secrets.choice(safe) for _ in range(32))
            db.session.add(User(
                username='admin',
                password_hash=generate_password_hash(password),
                is_admin=True,
            ))
            db.session.commit()
            print("\n" + "="*60)
            print("🎭 SHOWWISE — DATABASE INITIALIZED")
            print("="*60)
            print(f"\n  Username: admin\n  Password: {password}\n")
            print("⚠️  Change this password after first login!\n")
            print("="*60 + "\n")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    app = create_app()
    init_db(app)
    port = int(os.environ.get('PORT', 5002))
    app.run(host='0.0.0.0', port=port, debug=False)
