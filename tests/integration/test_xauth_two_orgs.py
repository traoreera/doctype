"""Un compte membre de DEUX organisations, sur un vrai hôte xcore et le vrai xauth : ce qui ferme ses sessions les ferme dans les deux.

xcore range le cache d'un plugin sous l'organisation de la requête en cours (`tenancy.isolate_cache`) : « fermer toutes mes sessions » depuis une
organisation laissait bon, jusqu'à son expiration, le jeton d'accès ouvert dans l'autre. Les tests d'xauth le prouvent derrière le vrai middleware ; celui-ci
le prouve là où cela compte, sur les routes du moteur.
"""

import pytest

from tests.integration.conftest import boot_host
from tests.integration.test_xauth_real import PLUGINS, RITA, admin, login
from tests.support import XAUTH_DIR

pytestmark = pytest.mark.skipif(not (XAUTH_DIR / "plugin.yaml").is_file(), reason=f"xauth absent ({XAUTH_DIR}) : pas de vrai module de connexion à démarrer")


async def in_two_organisations(h) -> tuple[dict, dict]:
    """Rita crée son organisation, puis l'administrateur l'invite dans la sienne : une session ouverte dans chacune."""
    adm = await admin(h)
    reg = await h.client.post("/app/auth/register", json={"email": RITA[0], "password": RITA[1]})
    assert reg.status_code == 201, reg.text
    first = await login(h, *RITA)
    made = await h.client.post("/app/auth/setup/create", json={"refresh_token": first["refresh_token"], "name": "Chez Rita", "slug": "chez-rita"})
    assert made.status_code == 200, made.text
    hers = made.json()
    inv = await h.client.post("/app/auth/invites/", json={"tenant_id": adm["tenant_id"], "email": RITA[0]}, headers={"Authorization": f"Bearer {adm['access_token']}"})
    assert inv.status_code == 201, inv.text
    acc = await h.client.post("/app/auth/invites/accept", json={"token": inv.json()["token"], "user_id": first["user_id"]}, headers={"Authorization": f"Bearer {hers['access_token']}"})
    assert acc.status_code in (200, 201), acc.text
    theirs = await login(h, *RITA, adm["tenant_id"])
    assert theirs["tenant_id"] == adm["tenant_id"] != hers["tenant_id"]
    h.client.cookies.clear()  # seul l'en-tête dit, ensuite, sous quelle organisation une requête se présente
    return hers, theirs


async def engine(h, session) -> int:
    return (await h.http("GET", "/meta", token=session["access_token"], tenant=session["tenant_id"])).status_code


async def test_closing_every_session_from_one_organisation_closes_the_other_one_s_token_on_the_engine(tmp_path):
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        hers, theirs = await in_two_organisations(h)
        assert (await engine(h, hers), await engine(h, theirs)) == (200, 200)

        closed = await h.client.delete("/app/auth/auth/sessions", headers={"Authorization": f"Bearer {hers['access_token']}"})

        assert closed.status_code == 204, closed.text
        assert (await engine(h, hers), await engine(h, theirs)) == (401, 401)


async def test_a_logged_out_token_is_refused_by_the_first_door(tmp_path):
    """Avant toute route : c'est le middleware d'xcore qui répond, et plus seulement le second décodage."""
    async with boot_host(tmp_path, xauth=True, inline_plugins=PLUGINS, operator_doctypes=False) as h:
        adm = await admin(h)
        h.client.cookies.clear()

        out = await h.client.post("/app/auth/logout", json={"refresh_token": adm["refresh_token"]}, headers={"Authorization": f"Bearer {adm['access_token']}"})

        assert out.status_code == 204, out.text
        refused = await h.http("GET", "/meta", token=adm["access_token"], tenant=adm["tenant_id"])
        assert (refused.status_code, refused.json().get("error")) == (401, "authentication_required"), refused.text
