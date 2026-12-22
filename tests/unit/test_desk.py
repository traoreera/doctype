"""Les routes publiques du Desk : fichiers statiques et configuration, rien d'autre (src/xcore_doctype/api/desk.py)."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from xcore_doctype.api.desk import DeskSettings, build_desk_router
from xcore_doctype.core.errors import ConfigurationError

PREFIX = "/app/xcore-doctype"


@pytest.fixture
def dist(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<!doctype html><title>Desk</title><script type=module src=./assets/app-1a2b3c.js></script>")
    (d / "assets" / "app-1a2b3c.js").write_text("console.log('desk')")
    (d / "assets" / "index-9f.css").write_text("body{margin:0}")
    (d / "assets" / "inter.woff2").write_bytes(b"wOF2\x00\x01")
    (d / "assets" / "blob.bin").write_bytes(b"\x00\x01")
    (d / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (tmp_path / "secret.txt").write_text("TOP SECRET")  # hors du build : ne doit jamais sortir
    return d


def client_for(dist, prefix=PREFIX, pwa=None, **settings):
    # Les réglages passent par le même chemin que le manifeste (`from_plugin_config`), bloc `pwa` compris.
    block = {"dist_dir": str(dist), **settings, **({"pwa": pwa} if pwa is not None else {})}
    app = FastAPI()
    app.include_router(build_desk_router(DeskSettings.from_plugin_config({"doctype": {"desk": block}})), prefix=prefix)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t"), app


@pytest.fixture
async def c(dist):
    client, _ = client_for(dist)
    async with client:
        yield client


class TestIndex:
    async def test_served_with_a_strict_policy(self, c):
        r = await c.get(f"{PREFIX}/desk/")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert "<title>Desk</title>" in r.text
        csp = r.headers["content-security-policy"]
        for directive in ("default-src 'self'", "script-src 'self'", "object-src 'none'", "frame-ancestors 'none'", "base-uri 'self'", "form-action 'self'"):
            assert directive in csp, directive
        assert "unsafe-eval" not in csp and "script-src 'self' 'unsafe-inline'" not in csp  # pas de script en ligne
        assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cache-control"] == "no-cache" and r.headers["referrer-policy"] == "no-referrer"

    async def test_the_slashless_url_redirects_relatively(self, c):
        r = await c.get(f"{PREFIX}/desk", follow_redirects=False)
        assert r.status_code == 307 and r.headers["location"] == "desk/"  # reste juste sous n'importe quel préfixe

    async def test_the_policy_allows_a_cross_origin_login_server_only_when_configured(self, dist):
        client, _ = client_for(dist, login_url="https://auth.example.com/login")
        async with client:
            csp = (await client.get(f"{PREFIX}/desk/")).headers["content-security-policy"]
        assert "connect-src 'self' https://auth.example.com" in csp
        client, _ = client_for(dist, login_url="/app/auth/login")
        async with client:
            assert "connect-src 'self';" in (await client.get(f"{PREFIX}/desk/")).headers["content-security-policy"]


class TestFiles:
    async def test_hashed_assets_are_cached_forever(self, c):
        r = await c.get(f"{PREFIX}/desk/assets/app-1a2b3c.js")
        assert r.status_code == 200 and r.text == "console.log('desk')"
        assert r.headers["content-type"].startswith("text/javascript")
        assert r.headers["access-control-allow-origin"] == "*"  # scripts importés par le WebView Tauri, sans cookies
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"

    @pytest.mark.parametrize("name, media", [("app-1a2b3c.js", "text/javascript"), ("index-9f.css", "text/css")])
    async def test_scripts_and_styles_travel_compressed_with_the_same_headers(self, c, name, media):
        url = f"{PREFIX}/desk/assets/{name}"
        plain = await c.get(url, headers={"Accept-Encoding": "identity"})
        for _ in range(2):  # la seconde sort du cache
            packed = await c.get(url, headers={"Accept-Encoding": "br, gzip"})
            assert packed.status_code == 200 and packed.headers["content-encoding"] == "gzip" and packed.text == plain.text
            assert packed.headers["content-type"].startswith(media)
        assert "content-encoding" not in plain.headers
        assert plain.headers["vary"] == packed.headers["vary"] == "Accept-Encoding"  # un cache partagé ne mélange pas les deux formes
        for h in ("cache-control", "x-content-type-options", "access-control-allow-origin"):
            assert plain.headers.get(h) == packed.headers.get(h), h

    @pytest.mark.parametrize("accept", ["", "br", "gzip;q=0", "gzip; q=0.0", "gzip;q=0;foo=bar", "*, gzip;q=0", "gzip;q=x", "xgzip"])
    async def test_a_client_that_does_not_take_gzip_gets_the_file_as_is(self, c, accept):
        r = await c.get(f"{PREFIX}/desk/assets/app-1a2b3c.js", headers={"Accept-Encoding": accept})
        assert r.text == "console.log('desk')" and "content-encoding" not in r.headers

    @pytest.mark.parametrize("accept", ["*", "*;q=1, identity;q=0", "br;q=1, gzip;q=0.5"])
    async def test_a_wildcard_takes_gzip(self, c, accept):
        assert (await c.get(f"{PREFIX}/desk/assets/app-1a2b3c.js", headers={"Accept-Encoding": accept})).headers["content-encoding"] == "gzip"

    async def test_only_hashed_scripts_and_styles_are_compressed(self, c):
        for path in ("assets/inter.woff2", "favicon.svg", ""):
            assert "content-encoding" not in (await c.get(f"{PREFIX}/desk/{path}", headers={"Accept-Encoding": "gzip"})).headers, path

    @pytest.mark.parametrize(
        "path, media",
        [("assets/index-9f.css", "text/css"), ("assets/inter.woff2", "font/woff2"), ("favicon.svg", "image/svg+xml"), ("assets/blob.bin", "application/octet-stream")],
    )
    async def test_media_types_do_not_depend_on_the_system(self, c, path, media):
        r = await c.get(f"{PREFIX}/desk/{path}")
        assert r.status_code == 200 and r.headers["content-type"].startswith(media) and r.headers["x-content-type-options"] == "nosniff"

    async def test_files_outside_assets_are_not_cached_forever(self, c):
        assert (await c.get(f"{PREFIX}/desk/favicon.svg")).headers["cache-control"] == "no-cache"

    @pytest.mark.parametrize(
        "path",
        [
            "../secret.txt",
            "%2e%2e/secret.txt",
            "..%2fsecret.txt",
            "%2e%2e%2fsecret.txt",
            "assets/../../secret.txt",
            "assets/%2e%2e/%2e%2e/secret.txt",
            "..%5csecret.txt",
            "/etc/passwd",
            "%2fetc%2fpasswd",
            "assets/../../../etc/passwd",
            "assets%00.js",
            "assets/app-1a2b3c.js%00.png",
            "%00",
            "assets/",
            "assets",
            "nope.js",
            "x" * 5000,
        ],
    )
    async def test_nothing_outside_the_build_is_ever_served(self, c, path):
        r = await c.get(f"{PREFIX}/desk/{path}")
        assert r.status_code == 404, (path, r.status_code, r.text[:80])
        assert "TOP SECRET" not in r.text and "root:" not in r.text

    async def test_a_symlink_that_leaves_the_build_is_refused(self, c, dist, tmp_path):
        (dist / "assets" / "link.txt").symlink_to(tmp_path / "secret.txt")
        r = await c.get(f"{PREFIX}/desk/assets/link.txt")
        assert r.status_code == 404 and "TOP SECRET" not in r.text

    async def test_a_symlink_inside_the_build_is_fine(self, c, dist):
        (dist / "assets" / "alias.js").symlink_to(dist / "assets" / "app-1a2b3c.js")
        assert (await c.get(f"{PREFIX}/desk/assets/alias.js")).status_code == 200

    @pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
    async def test_read_only(self, c, method):
        for path in ("desk/", "desk/assets/app-1a2b3c.js", "desk/config.json"):
            assert (await c.request(method, f"{PREFIX}/{path}", json={})).status_code == 405


class TestConfig:
    async def test_it_tells_the_desk_where_the_api_is_from_the_request_itself(self, c):
        r = await c.get(f"{PREFIX}/desk/config.json")
        assert r.json() == {"api_base": PREFIX, "login_url": None, "extensions": [], "developer": False, "realtime": False, "automations": False, "language": "fr"}
        assert r.headers["cache-control"] == "no-store"

    @pytest.mark.parametrize("prefix", ["/plugin/xcore-doctype", "/a/b/c/d", "/x"])
    async def test_it_follows_whatever_prefix_xcore_mounts_the_plugin_under(self, dist, prefix):
        client, _ = client_for(dist, prefix=prefix)
        async with client:
            assert (await client.get(f"{prefix}/desk/config.json")).json()["api_base"] == prefix

    async def test_login_url(self, dist):
        client, _ = client_for(dist, login_url="/app/auth/login")
        async with client:
            assert (await client.get(f"{PREFIX}/desk/config.json")).json()["login_url"] == "/app/auth/login"

    @pytest.mark.parametrize(
        "prefix, login",
        [("/app/xcore-doctype", "/app/auth/login"), ("/plugin/xcore-doctype", "/plugin/auth/login"), ("/a/b/c/xcore-doctype", "/a/b/c/auth/login")],
    )
    async def test_the_auth_sentinel_follows_the_prefix(self, dist, prefix, login):
        """« auth » ne fige pas `/app` : le Desk déduit `<préfixe>/auth/login` du préfixe réel sous lequel il est servi."""
        client, _ = client_for(dist, prefix=prefix, login_url="auth")
        async with client:
            assert (await client.get(f"{prefix}/desk/config.json")).json()["login_url"] == login

    async def test_it_contains_nothing_secret(self, c):
        assert set((await c.get(f"{PREFIX}/desk/config.json")).json()) == {"api_base", "login_url", "extensions", "developer", "realtime", "automations", "language"}  # realtime : un booléen (le flux existe), rien de secret


class TestNotBuilt:
    async def test_a_clear_message_when_the_build_is_missing(self, tmp_path):
        client, _ = client_for(tmp_path / "absent")
        async with client:
            for path in ("desk/", "desk/assets/app.js"):
                r = await client.get(f"{PREFIX}/{path}")
                assert r.status_code == 503 and r.json()["detail"]["code"] == "desk_not_built" and "pnpm build" in r.json()["detail"]["msg"]
            assert (await client.get(f"{PREFIX}/desk/config.json")).status_code == 200  # la config ne dépend pas du build


class TestSchema:
    async def test_desk_routes_stay_out_of_the_api_documentation(self, dist):
        _, app = client_for(dist)
        assert not [p for p in app.openapi()["paths"] if "desk" in p]


class TestSettings:
    def parse(self, block):
        return DeskSettings.from_plugin_config({"doctype": {"desk": block}})

    def test_defaults(self):
        s = DeskSettings.from_plugin_config({})
        assert (s.enabled, s.login_url) == (True, None) and s.dist_dir.name == "dist"

    def test_values(self):
        s = self.parse({"enabled": False, "login_url": "https://a.example/login", "dist_dir": "~/desk"})
        assert (s.enabled, s.login_url) == (False, "https://a.example/login") and s.dist_dir.name == "desk"

    @pytest.mark.parametrize("url", ["/app/auth/login", "https://a.example/x", "http://localhost:8000/login", "auth"])
    def test_valid_login_urls(self, url):
        assert self.parse({"login_url": url}).login_url == url

    @pytest.mark.parametrize(
        "block",
        [
            {"login_url": "app/auth/login"},  # ni chemin ni URL
            {"login_url": "//evil.example/login"},  # schéma implicite : hors du site
            {"login_url": "javascript:alert(1)"},
            {"login_url": "ftp://a/b"},
            {"login_url": "/a b"},
            {"login_url": "/a\nb"},
            {"login_url": "/" + "x" * 300},
            {"login_url": 5},
            {"enabled": "yes"},
            {"enabled": 1},
            {"dist_dir": ""},
            {"dist_dir": 5},
            {"unknown": 1},
            "oups",
            ["a"],
        ],
    )
    def test_rejected(self, block):
        with pytest.raises(ConfigurationError):
            self.parse(block)


# ── D28 : les extensions JavaScript des plugins ────────────────────────────────────────────────────────────────────

from xcore_doctype.features.desk_extensions import DeskExtensions  # noqa: E402
from xcore_doctype.core.errors import InvalidDefinition  # noqa: E402


@pytest.fixture
def ext_dir(tmp_path):
    d = tmp_path / "plugins" / "sales" / "desk"
    (d / "chunks").mkdir(parents=True)
    (d / "index.js").write_text("export default { name: 'sales', apiVersion: 1, setup() {} }")
    (d / "chunks" / "panel.js").write_text("export const x = 1")
    (d / "style.css").write_text(".x{}")
    (d / "page.html").write_text("<script>alert(1)</script>")
    (d / "notes.unknown").write_text("?")
    (tmp_path / "plugins" / "sales" / "secret.py").write_text("KEY = 'x'")
    return d


def ext_client(dist, extensions, **settings):
    app = FastAPI()
    app.include_router(build_desk_router(DeskSettings(dist_dir=dist, **settings), extensions), prefix=PREFIX)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


class TestDeveloperMode:
    """Le constructeur de DocTypes (devtools.py) : fermé par défaut, ouvert par le manifeste, et le Desk le sait par `config.json`."""

    def test_closed_by_default_and_a_boolean_only(self):
        assert DeskSettings.from_plugin_config({}).developer_mode is False
        assert DeskSettings.from_plugin_config({"doctype": {"desk": {"developer_mode": True}}}).developer_mode is True
        for bad in ("true", 1, None):
            with pytest.raises(ConfigurationError, match="developer_mode"):
                DeskSettings.from_plugin_config({"doctype": {"desk": {"developer_mode": bad}}})

    async def test_config_json_tells_the_desk(self, tmp_path):
        dist = tmp_path / "dist"
        dist.mkdir()
        (dist / "index.html").write_text("<html></html>")
        for flag in (False, True):
            app = FastAPI()
            app.include_router(build_desk_router(DeskSettings(dist_dir=dist, developer_mode=flag), DeskExtensions([])), prefix=PREFIX)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                assert (await c.get(f"{PREFIX}/desk/config.json")).json()["developer"] is flag


class TestExtensions:
    def test_settings_name_the_allowed_plugins(self):
        # Par défaut TOUTES : la liste, c'est le code des plugins (`load_desk`) ; l'opérateur restreint ou ferme s'il le veut.
        assert DeskSettings.from_plugin_config({}).extensions == ("*",)
        assert DeskSettings.from_plugin_config({"doctype": {"desk": {"extensions": None}}}).extensions == ("*",)
        assert DeskSettings.from_plugin_config({"doctype": {"desk": {"extensions": []}}}).extensions == ()
        assert DeskSettings.from_plugin_config({"doctype": {"desk": {"extensions": ["sales", "*"]}}}).extensions == ("sales", "*")
        for bad in ("sales", ["Sales"], ["../x"], [1]):
            with pytest.raises(ConfigurationError, match="extensions"):
                DeskSettings.from_plugin_config({"doctype": {"desk": {"extensions": bad}}})

    def test_registration_rules(self, ext_dir, tmp_path):
        exts = DeskExtensions(["sales"])
        assert exts.register("sales", ext_dir) is True
        with pytest.raises(InvalidDefinition, match="déjà"):
            exts.register("sales", ext_dir)
        with pytest.raises(InvalidDefinition, match="index.js"):
            exts.register("stock", tmp_path)
        with pytest.raises(InvalidDefinition, match="nom"):
            exts.register("my-plugin", ext_dir)
        assert exts.register("hr", ext_dir) is False  # pas autorisée : déclarée, jamais servie
        assert [e.name for e in exts.served()] == ["sales"] and exts.get("hr") is None

    def test_the_version_follows_the_content(self, ext_dir):
        a = DeskExtensions(["*"])
        a.register("sales", ext_dir)
        (ext_dir / "chunks" / "panel.js").write_text("export const x = 2")
        b = DeskExtensions(["*"])
        b.register("sales", ext_dir)
        assert a.get("sales").version != b.get("sales").version
        assert b.get("sales").url == f"ext/sales/index.js?v={b.get('sales').version}"

    async def test_only_allowed_extensions_are_listed_and_served(self, dist, ext_dir):
        exts = DeskExtensions(["sales"])
        exts.register("sales", ext_dir)
        exts.register("hr", ext_dir)
        async with ext_client(dist, exts) as c:
            config = (await c.get(f"{PREFIX}/desk/config.json")).json()
            assert config["extensions"] == [{"name": "sales", "url": exts.get("sales").url}]
            r = await c.get(f"{PREFIX}/desk/ext/sales/index.js")
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
            assert r.headers["access-control-allow-origin"] == "*"  # ES modules cross-origin : code public, sans credentials
            assert r.headers["cache-control"] == "no-cache" and r.headers["x-content-type-options"] == "nosniff"
            chunk = await c.get(f"{PREFIX}/desk/ext/sales/chunks/panel.js")
            assert chunk.status_code == 200 and chunk.headers["access-control-allow-origin"] == "*"
            style = await c.get(f"{PREFIX}/desk/ext/sales/style.css")
            assert style.headers["content-type"].startswith("text/css") and "access-control-allow-origin" not in style.headers
            for path in ("hr/index.js", "ghost/index.js", "sales/page.html", "sales/notes.unknown", "sales/../secret.py",
                         "sales/%2e%2e/secret.py", "sales/missing.js"):
                assert (await c.get(f"{PREFIX}/desk/ext/{path}")).status_code == 404, path

    async def test_a_symlink_out_of_the_extension_is_refused(self, dist, ext_dir, tmp_path):
        # La cible est un `.js` servi s'il était dans le dossier : seule la garde du lien symbolique peut la refuser.
        (tmp_path / "plugins" / "sales" / "outside.js").write_text("export const secret = 1")
        (ext_dir / "leak.js").symlink_to(tmp_path / "plugins" / "sales" / "outside.js")
        exts = DeskExtensions(["*"])
        exts.register("sales", ext_dir)
        async with ext_client(dist, exts) as c:
            assert (await c.get(f"{PREFIX}/desk/ext/sales/leak.js")).status_code == 404

    def test_the_path_guard_itself(self, ext_dir, tmp_path):
        """httpx normalise `..` avant d'envoyer : la garde se prouve donc aussi en direct, sur des chemins qui sortent vraiment."""
        from xcore_doctype.api.desk_build import _safe_file

        (tmp_path / "plugins" / "sales" / "outside.js").write_text("x")
        root = ext_dir.resolve()
        assert _safe_file(root, "index.js") == root / "index.js"
        assert _safe_file(root, "chunks/panel.js") == root / "chunks" / "panel.js"
        for bad in ("../outside.js", "chunks/../../outside.js", "/etc/passwd", "../secret.py", "chunks", "nul\x00.js"):
            assert _safe_file(root, bad) is None, bad

    async def test_desk_index_html_carries_the_same_policy_as_desk(self, dist):
        body = '{"imports":{"vue":"./shared/vue.js"}}'
        (dist / "index.html").write_text(f'<!doctype html><script type="importmap">{body}</script><title>Desk</title>')
        async with ext_client(dist, DeskExtensions()) as c:
            root = await c.get(f"{PREFIX}/desk/")
            direct = await c.get(f"{PREFIX}/desk/index.html")
        assert direct.status_code == 200 and "<title>Desk</title>" in direct.text
        for header in ("content-security-policy", "x-frame-options", "cache-control"):
            assert direct.headers[header] == root.headers[header], header

    async def test_the_import_map_is_allowed_by_its_hash_only(self, dist):
        import base64
        import hashlib

        body = '{"imports":{"vue":"./shared/vue.js"}}'
        (dist / "index.html").write_text(f'<!doctype html><script type="importmap">{body}</script><title>Desk</title>')
        async with ext_client(dist, DeskExtensions()) as c:
            csp = (await c.get(f"{PREFIX}/desk/")).headers["content-security-policy"]
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"script-src 'self' 'sha256-{digest}';" in csp
        assert "unsafe-inline'" not in csp.split("style-src")[0]


def test_install_warns_when_the_installed_manifest_still_closes_every_extension(tmp_path):
    """L'ancien défaut LIVRÉ était `extensions: []` ; un manifeste installé est gardé, il fermerait tout en silence."""
    from xcore_doctype.cli import diagnose

    (tmp_path / "app" / "xcore-doctype").mkdir(parents=True)
    (tmp_path / "integration.yaml").write_text("plugins:\n  directory: ./app\n", encoding="utf-8")
    manifest = tmp_path / "app" / "xcore-doctype" / "plugin.yaml"

    def said(text: str) -> list[str]:
        manifest.write_text(text, encoding="utf-8")
        return [f.message for f in diagnose(tmp_path / "integration.yaml", tmp_path / "app")]

    assert any("AUCUNE extension du Desk" in m for m in said("doctype:\n  desk:\n    extensions: []\n"))
    assert not any("AUCUNE extension du Desk" in m for m in said("doctype:\n  desk:\n    extensions: [sales]\n"))
    assert not any("AUCUNE extension du Desk" in m for m in said("doctype:\n  desk:\n    enabled: true\n"))


class TestInstallable:
    """PWA : manifeste, icônes et page viennent du bloc `pwa` du YAML (src/xcore_doctype/pwa.py), servis par le serveur."""

    PNG = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 16  # une signature PNG suffit : le serveur ne décode pas l'image

    @pytest.fixture
    def icons(self, tmp_path):
        d = tmp_path / "branding"
        d.mkdir()
        (d / "icon-192.png").write_bytes(self.PNG)
        (d / "icon-512.png").write_bytes(self.PNG + b"512")
        return d

    def pwa_client(self, dist, pwa, **settings):
        return client_for(dist, pwa=pwa, **settings)

    async def test_the_policy_names_the_manifest_and_the_worker_origin(self, c):
        csp = (await c.get(f"{PREFIX}/desk/")).headers["content-security-policy"]
        assert "manifest-src 'self'" in csp and "worker-src 'self'" in csp

    async def test_the_manifest_is_built_from_the_yaml(self, dist, icons):
        block = {
            "name": "Mon ERP",
            "short_name": "ERP",
            "lang": "fr-FR",
            "display": "fullscreen",
            "theme_color": "#112233",
            "background_color": "#fafafa",
            "icons": [{"src": str(icons / "icon-192.png"), "sizes": "192x192"}, {"src": str(icons / "icon-512.png"), "sizes": "512x512", "purpose": "maskable"}],
        }
        client, _ = self.pwa_client(dist, block)
        async with client:
            r = await client.get(f"{PREFIX}/desk/manifest.webmanifest")
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
        m = r.json()
        assert (m["name"], m["short_name"], m["lang"], m["display"]) == ("Mon ERP", "ERP", "fr-FR", "fullscreen")
        assert (m["theme_color"], m["background_color"]) == ("#112233", "#fafafa")
        assert m["start_url"] == "./" and m["scope"] == "./"
        assert m["icons"] == [
            {"src": "pwa/icon/0", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "pwa/icon/1", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ]

    async def test_each_declared_icon_is_served_by_the_desk(self, dist, icons):
        block = {"icons": [{"src": str(icons / "icon-192.png"), "sizes": "192x192"}, {"src": str(icons / "icon-512.png"), "sizes": "512x512"}]}
        client, _ = self.pwa_client(dist, block)
        async with client:
            first = await client.get(f"{PREFIX}/desk/pwa/icon/0")
            second = await client.get(f"{PREFIX}/desk/pwa/icon/1")
            missing = await client.get(f"{PREFIX}/desk/pwa/icon/2")
        assert first.content == self.PNG and first.headers["content-type"] == "image/png"
        assert second.content == self.PNG + b"512"
        assert missing.status_code == 404

    async def test_the_page_carries_the_configured_title_colour_and_icon(self, dist, icons):
        block = {"name": "Mon <ERP>", "theme_color": "#112233", "icons": [{"src": str(icons / "icon-192.png"), "sizes": "192x192"}]}
        (dist / "index.html").write_text(
            '<!doctype html><title>Desk</title><meta name="theme-color" content="#1f3a5f" />'
            '<link rel="icon" type="image/png" sizes="192x192" href="./icons/icon-192.png" />'
            '<link rel="apple-touch-icon" href="./icons/icon-192.png" /><script type=importmap>{"imports":{}}</script>'
        )
        client, _ = self.pwa_client(dist, block)
        async with client:
            r = await client.get(f"{PREFIX}/desk/")
        assert "<title>Mon &lt;ERP&gt;</title>" in r.text
        assert '<meta name="theme-color" content="#112233"' in r.text
        assert 'rel="apple-touch-icon" href="pwa/icon/0"' in r.text and 'rel="icon" href="pwa/icon/0"' in r.text
        assert "<script type=importmap>" in r.text  # le reste du document est intact

    async def test_the_policy_still_allows_the_import_map_after_the_page_is_rewritten(self, dist, icons):
        import hashlib

        (dist / "index.html").write_text('<!doctype html><title>Desk</title><script type="importmap">{"imports":{"vue":"./shared/vue.js"}}</script>')
        digest = hashlib.sha256(b'{"imports":{"vue":"./shared/vue.js"}}').digest()
        import base64

        client, _ = self.pwa_client(dist, {"name": "Autre", "icons": [{"src": str(icons / "icon-192.png"), "sizes": "192x192"}]})
        async with client:
            csp = (await client.get(f"{PREFIX}/desk/")).headers["content-security-policy"]
        assert f"'sha256-{base64.b64encode(digest).decode()}'" in csp

    async def test_defaults_use_the_icons_of_the_build(self, dist):
        (dist / "icons").mkdir()
        (dist / "icons" / "icon-192.png").write_bytes(self.PNG)
        (dist / "icons" / "icon-512.png").write_bytes(self.PNG)
        client, _ = client_for(dist)
        async with client:
            m = (await client.get(f"{PREFIX}/desk/manifest.webmanifest")).json()
        assert m["name"] == "Desk" and [i["sizes"] for i in m["icons"]] == ["192x192", "512x512"]

    async def test_the_worker_and_the_manifest_of_a_root_mounted_desk(self, dist, icons):
        from xcore_doctype.features.mount import Config, mount_desk

        app = FastAPI()
        mount_desk(app, Config(path="/", api_base="https://api.example.com", dist_dir=dist, pwa={"name": "Racine", "icons": [{"src": str(icons / "icon-192.png"), "sizes": "192x192"}]}))
        (dist / "sw.js").write_text("self.addEventListener('fetch', () => {})")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
            m = (await client.get("/manifest.webmanifest")).json()
            assert m["name"] == "Racine" and m["icons"][0]["src"] == "pwa/icon/0"
            assert (await client.get("/pwa/icon/0")).content == self.PNG
            assert (await client.get("/sw.js")).headers["content-type"].startswith("text/javascript")

    async def test_the_worker_is_served_with_its_media_type_and_no_cache(self, c, dist):
        (dist / "sw.js").write_text("self.addEventListener('fetch', () => {})")
        w = await c.get(f"{PREFIX}/desk/sw.js")
        assert w.status_code == 200 and w.headers["content-type"].startswith("text/javascript")
        assert w.headers["cache-control"] == "no-cache"

    @pytest.mark.parametrize(
        "block",
        [
            {"colour": "red"},  # clé inconnue : faute de frappe
            {"theme_color": "red"},
            {"background_color": "#abc"},
            {"display": "kiosk"},
            {"lang": "français"},
            {"name": "   "},
            {"name": "x" * 81},
            {"icons": []},
            {"icons": [{"src": "/does/not/exist.png", "sizes": "192x192"}]},
            {"icons": [{"src": "icon.gif", "sizes": "192x192"}]},
            {"icons": [{"src": "x.png", "sizes": "big"}]},
            {"icons": [{"src": "x.png", "sizes": "192x192", "purpose": "fancy"}]},
            {"icons": [{"src": "x.png"}]},
        ],
    )
    def test_a_wrong_block_refuses_at_startup(self, tmp_path, icons, block):
        from xcore_doctype.features.pwa import PwaSettings

        if block.get("icons") and block["icons"][0].get("src") == "x.png":
            block = {**block, "icons": [{**block["icons"][0], "src": str(icons / "icon-192.png")}]}
        with pytest.raises(ConfigurationError):
            PwaSettings.from_block(block, tmp_path)

    def test_an_icon_smaller_than_192_is_refused(self, tmp_path, icons):
        from xcore_doctype.features.pwa import PwaSettings

        with pytest.raises(ConfigurationError, match="192"):
            PwaSettings.from_block({"icons": [{"src": str(icons / "icon-192.png"), "sizes": "96x96"}]}, tmp_path)

    def test_the_yaml_block_is_read_by_the_desk_settings(self, tmp_path, icons):
        settings = DeskSettings.from_plugin_config({"doctype": {"desk": {"pwa": {"name": "Depuis le YAML", "icons": [{"src": str(icons / "icon-192.png"), "sizes": "192x192"}]}}}})
        assert settings.pwa.name == "Depuis le YAML" and settings.pwa.icons[0].sizes == "192x192"
