"""
app.py — Mixtape

Flask application factory and database setup.
"""

from flask import Flask, jsonify, request
from flask_sqlalchemy import SQLAlchemy
import os

db = SQLAlchemy()


def create_app(config=None):
    app = Flask(__name__)

    # Default configuration
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "DATABASE_URL", "sqlite:///mixtape.db"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-key")

    if config:
        app.config.update(config)

    db.init_app(app)

    # Register blueprints
    from routes.songs import songs_bp
    from routes.playlists import playlists_bp
    from routes.users import users_bp
    from routes.feed import feed_bp

    app.register_blueprint(songs_bp, url_prefix="/songs")
    app.register_blueprint(playlists_bp, url_prefix="/playlists")
    app.register_blueprint(users_bp, url_prefix="/users")
    app.register_blueprint(feed_bp, url_prefix="/feed")

    @app.route("/")
    def index():
        """Dev convenience: list every registered route so the browser shows
        something useful instead of a bare 404. Not part of the bug hunt."""
        routes = []
        for rule in app.url_map.iter_rules():
            if rule.endpoint == "static":
                continue
            methods = sorted(rule.methods - {"HEAD", "OPTIONS"})
            routes.append((sorted(methods), str(rule)))
        routes.sort(key=lambda r: r[1])

        if request.accept_mimetypes.best == "application/json":
            return jsonify(
                {"routes": [{"methods": m, "rule": r} for m, r in routes]}
            )

        rows = "".join(
            f"<tr><td>{', '.join(m)}</td>"
            f"<td><code>{r.replace('<', '&lt;').replace('>', '&gt;')}</code></td></tr>"
            for m, r in routes
        )
        return f"""<!doctype html>
<title>Mixtape API</title>
<style>
  body {{ font-family: -apple-system, system-ui, sans-serif; margin: 2rem; }}
  h1 {{ margin-bottom: 0.25rem; }}
  p.note {{ color: #666; margin-top: 0; }}
  table {{ border-collapse: collapse; margin-top: 1rem; }}
  td {{ padding: 6px 14px; border-bottom: 1px solid #eee; }}
  td:first-child {{ color: #b00; font-weight: 600; white-space: nowrap; }}
  code {{ font-size: 0.95rem; }}
</style>
<h1>Mixtape API</h1>
<p class="note">JSON API — no HTML pages. Available routes
(<code>&lt;...&gt;</code> = UUID path params):</p>
<table>{rows}</table>"""

    with app.app_context():
        db.create_all()

    return app


if __name__ == "__main__":
    app = create_app()
    app.run(debug=True)
