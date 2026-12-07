use std::collections::HashMap;

use tauri::State;

use crate::app::Desktop;
use crate::network::{base64_decode_text, send, ApiCall};
use crate::session::{self, Failure};

/// Ce qu'une connexion rend à la page : le corps sans jetons et l'état de session.
#[derive(serde::Serialize)]
pub(crate) struct AuthReply {
    status: u16,
    body: serde_json::Value,
    state: session::State,
}

/// Poster une réponse d'authentification, la juger et ranger ce qu'elle laisse.
async fn exchange(state: &State<'_, Desktop>, call: ApiCall) -> Result<AuthReply, Failure> {
    let reply = send(&state.origins, &call, None).await?;
    let text = base64_decode_text(&reply.body)?;
    let mut parsed: serde_json::Value =
        serde_json::from_str(&text).unwrap_or(serde_json::Value::Null);
    if (200..300).contains(&reply.status) {
        state
            .session
            .apply(session::outcome_of(&parsed))
            .map_err(|e| Failure::local("session_invalid", e))?;
    }
    session::strip_tokens(&mut parsed);
    Ok(AuthReply {
        status: reply.status,
        body: parsed,
        state: state.session.state(),
    })
}

/// La connexion garde les jetons dans le processus plutôt que de les faire transiter par la page.
#[tauri::command]
pub(crate) async fn auth_exchange(
    state: State<'_, Desktop>,
    url: String,
    body: String,
) -> Result<AuthReply, Failure> {
    let call = ApiCall {
        method: "POST".into(),
        url,
        headers: HashMap::from([("Content-Type".into(), "application/json".into())]),
        body: Some(body),
        upload: None,
    };
    exchange(&state, call).await
}

/// Renouvellement partagé et sérialisé pour toutes les fenêtres du processus.
#[tauri::command]
pub(crate) async fn session_refresh(state: State<'_, Desktop>) -> Result<session::State, Failure> {
    renew(&state).await
}

pub(crate) async fn renew(state: &State<'_, Desktop>) -> Result<session::State, Failure> {
    let _held = state.session.renewing.lock().await;
    let before = state
        .session
        .tokens()
        .ok_or_else(|| Failure::local("session_absent", "Aucune session à renouveler"))?;
    if before.refresh.is_empty() {
        return Err(Failure::local("session_not_renewable", "Cette session ne se renouvelle pas : le serveur n'a donné aucun jeton de renouvellement"));
    }
    if let Some(now) = state.session.tokens() {
        if now.access != before.access {
            return Ok(state.session.state());
        }
    }
    let url = state.refresh_url.clone().ok_or_else(|| {
        Failure::local(
            "refresh_url_missing",
            "Aucune adresse de renouvellement n'est configurée",
        )
    })?;
    let body = serde_json::json!({ "refresh_token": before.refresh }).to_string();
    let call = ApiCall {
        method: "POST".into(),
        url,
        headers: HashMap::from([("Content-Type".into(), "application/json".into())]),
        body: Some(body),
        upload: None,
    };
    let reply = send(&state.origins, &call, None).await?;
    let text = base64_decode_text(&reply.body)?;
    if !(200..300).contains(&reply.status) {
        state.session.forget();
        return Err(Failure::from_body(reply.status, &text));
    }
    let tokens = session::parse_tokens(&text).map_err(|e| Failure::local("session_invalid", e))?;
    state
        .session
        .adopt(&tokens)
        .map_err(|e| Failure::local("session_invalid", e))
}

/// Franchit une étape xauth avec le jeton conservé dans le processus.
async fn step(
    state: &State<'_, Desktop>,
    action: &str,
    mut fields: serde_json::Value,
) -> Result<AuthReply, Failure> {
    let url = state.auth_url(action).ok_or_else(|| {
        Failure::local(
            "auth_url_missing",
            format!("Aucune adresse d'authentification pour « {action} »"),
        )
    })?;
    let refresh = state.session.step_refresh().ok_or_else(|| {
        Failure::local(
            "session_absent",
            "Aucune connexion en cours : recommencez depuis l'écran de connexion",
        )
    })?;
    if let Some(map) = fields.as_object_mut() {
        map.insert("refresh_token".into(), serde_json::Value::String(refresh));
    }
    let call = ApiCall {
        method: "POST".into(),
        url,
        headers: HashMap::from([("Content-Type".into(), "application/json".into())]),
        body: Some(fields.to_string()),
        upload: None,
    };
    exchange(state, call).await
}

#[tauri::command]
pub(crate) async fn auth_select_tenant(
    state: State<'_, Desktop>,
    tenant_id: String,
) -> Result<AuthReply, Failure> {
    step(
        &state,
        "select-tenant",
        serde_json::json!({ "tenant_id": tenant_id }),
    )
    .await
}

#[tauri::command]
pub(crate) async fn auth_verify_mfa(
    state: State<'_, Desktop>,
    code: String,
) -> Result<AuthReply, Failure> {
    let mfa = state.session.pending().mfa;
    if mfa.is_empty() {
        return Err(Failure::local(
            "mfa_absent",
            "Aucune double authentification en cours",
        ));
    }
    step(
        &state,
        "auth/verify-mfa",
        serde_json::json!({ "code": code, "mfa_token": mfa }),
    )
    .await
}

#[tauri::command]
pub(crate) async fn auth_setup(
    state: State<'_, Desktop>,
    action: String,
    fields: serde_json::Value,
) -> Result<AuthReply, Failure> {
    let action = match action.as_str() {
        "create" | "join" => format!("setup/{action}"),
        other => {
            return Err(Failure::local(
                "setup_unknown",
                format!("Étape inconnue : « {other} »"),
            ))
        }
    };
    step(&state, &action, fields).await
}

/// Reconnaît les deux formes du lien profond `erp://oauth-callback`.
pub(crate) fn oauth_query(raw: &str) -> Option<serde_json::Value> {
    let url = url::Url::parse(raw).ok()?;
    if url.scheme() != "erp" {
        return None;
    }
    let target = url
        .host_str()
        .map(str::to_string)
        .unwrap_or_else(|| url.path().trim_matches('/').to_string());
    if target != "oauth-callback" {
        return None;
    }
    let map: serde_json::Map<String, serde_json::Value> = url
        .query_pairs()
        .map(|(k, v)| (k.into_owned(), serde_json::Value::String(v.into_owned())))
        .collect();
    Some(serde_json::Value::Object(map))
}

#[tauri::command]
pub(crate) fn auth_adopt_callback(state: State<'_, Desktop>) -> Result<AuthReply, Failure> {
    let held = state.session.take_callback().ok_or_else(|| {
        Failure::local(
            "callback_absent",
            "Aucun retour d'authentification en attente",
        )
    })?;
    state
        .session
        .apply(session::outcome_of(&held))
        .map_err(|e| Failure::local("session_invalid", e))?;
    let mut body = held;
    session::strip_tokens(&mut body);
    Ok(AuthReply {
        status: 200,
        body,
        state: state.session.state(),
    })
}

#[tauri::command]
pub(crate) fn session_state(state: State<'_, Desktop>) -> session::State {
    state.session.state()
}

/// Révoque au mieux côté serveur, puis oublie toujours la session locale.
#[tauri::command]
pub(crate) async fn session_forget(state: State<'_, Desktop>) -> Result<session::State, Failure> {
    if let (Some(url), Some(refresh)) = (
        state.auth_url("logout"),
        state
            .session
            .tokens()
            .map(|t| t.refresh)
            .filter(|r| !r.is_empty()),
    ) {
        let call = ApiCall {
            method: "POST".into(),
            url,
            headers: HashMap::from([("Content-Type".into(), "application/json".into())]),
            body: Some(serde_json::json!({ "refresh_token": refresh }).to_string()),
            upload: None,
        };
        let _ = send(&state.origins, &call, None).await;
    }
    state.session.forget();
    Ok(state.session.state())
}

#[cfg(test)]
mod tests {
    use super::oauth_query;

    #[test]
    fn un_retour_oauth_se_reconnait_sous_ses_deux_formes() {
        for raw in [
            "erp://oauth-callback?access_token=a&app_state=n",
            "erp:oauth-callback?access_token=a&app_state=n",
        ] {
            let query = oauth_query(raw).expect(raw);
            assert_eq!(query["app_state"], serde_json::json!("n"));
            assert_eq!(query["access_token"], serde_json::json!("a"));
        }
    }

    #[test]
    fn ce_qui_n_est_pas_un_retour_oauth_passe_tel_quel() {
        assert!(oauth_query("erp://invite?token=t").is_none());
        assert!(oauth_query("https://exemple.fr/oauth-callback?access_token=a").is_none());
        assert!(oauth_query("pas une adresse").is_none());
    }
}
