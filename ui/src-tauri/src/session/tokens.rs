//! Interprétation des jetons et réponses du protocole xauth.

/// Un jeton xauth tient largement là-dedans ; au-delà, ce n'est pas un jeton.
pub(crate) const MAX_TOKEN: usize = 8 * 1024;

/// Ce que le trousseau garde pour une origine : le jeton d'accès et celui de renouvellement.
#[derive(Clone, Debug, Default, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub(crate) struct Tokens {
    pub access: String,
    /// Vide quand le serveur n'en donne pas (un jeton de développement collé à la main ne se renouvelle pas).
    #[serde(default)]
    pub refresh: String,
}

impl Tokens {
    pub(crate) fn check(&self) -> Result<(), String> {
        if self.access.is_empty() {
            return Err("jeton d'accès vide".into());
        }
        if self.access.len() > MAX_TOKEN || self.refresh.len() > MAX_TOKEN {
            return Err(format!("jeton refusé : plus de {MAX_TOKEN} octets"));
        }
        Ok(())
    }
}

/// Les seules revendications utiles au Desk : l'identité xauth, le tenant et l'échéance. On ne VÉRIFIE pas la signature :
/// le serveur reste l'autorité. Les rôles, permissions et claims futurs ne franchissent pas la frontière vers la WebView.
/// Un jeton illisible ou sans `sub` rend `None` : le Desk ne prétend pas connaître une session sans identité.
pub(crate) fn claims(token: &str) -> Option<serde_json::Value> {
    let payload = token.split('.').nth(1)?;
    let bytes = base64_url(payload)?;
    let decoded: serde_json::Value = serde_json::from_slice(&bytes).ok()?;
    let source = decoded.as_object()?;
    let subject = source
        .get("sub")?
        .as_str()
        .filter(|value| !value.is_empty())?;
    let mut safe = serde_json::Map::new();
    safe.insert("sub".into(), serde_json::Value::String(subject.into()));

    for key in ["tenant_id", "email"] {
        if let Some(value) = source
            .get(key)
            .and_then(serde_json::Value::as_str)
            .filter(|value| !value.is_empty())
        {
            safe.insert(key.into(), serde_json::Value::String(value.into()));
        }
    }
    if source.get("exp").is_some_and(serde_json::Value::is_number) {
        safe.insert("exp".into(), source["exp"].clone());
    }

    if let Some(user) = source.get("user").and_then(serde_json::Value::as_object) {
        let nested = ["email", "tenant_id"]
            .into_iter()
            .filter_map(|key| {
                user.get(key)
                    .and_then(serde_json::Value::as_str)
                    .filter(|value| !value.is_empty())
                    .map(|value| (key.to_string(), serde_json::Value::String(value.into())))
            })
            .collect::<serde_json::Map<_, _>>();
        if !nested.is_empty() {
            safe.insert("user".into(), serde_json::Value::Object(nested));
        }
    }
    Some(serde_json::Value::Object(safe))
}

/// base64url sans remplissage, tel que l'écrit un JWT.
fn base64_url(input: &str) -> Option<Vec<u8>> {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut out = Vec::with_capacity(input.len() * 3 / 4);
    let (mut acc, mut bits) = (0u32, 0u32);
    for c in input.bytes() {
        let value = TABLE.iter().position(|&t| t == c)? as u32;
        acc = (acc << 6) | value;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Some(out)
}

/// L'origine du serveur, telle que `desk.json` la donne (`server` est une URL de page, pas une origine).
/// C'est elle qui nomme le compte du trousseau ET ce que `api_request` accepte de joindre.
pub(crate) fn origin_of(config: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(config).ok()?;
    let server = value.get("server")?.as_str()?;
    let url = url::Url::parse(server).ok()?;
    match url.scheme() {
        "http" | "https" => Some(url.origin().ascii_serialization()),
        _ => None,
    }
}

/// L'origine du service de connexion, quand `desk.json` en nomme un autre que le serveur (xauth peut vivre ailleurs).
pub(crate) fn login_origin(config: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(config).ok()?;
    let login = value.get("login")?.as_str()?;
    let url = url::Url::parse(login).ok()?;
    matches!(url.scheme(), "http" | "https").then(|| url.origin().ascii_serialization())
}

/// L'adresse de renouvellement, dérivée de celle de connexion : `…/login` -> `…/refresh`.
pub(crate) fn refresh_url(config: &str) -> Option<String> {
    auth_url(config, "refresh")
}

/// L'adresse d'une étape d'authentification, dérivée de celle de CONNEXION (`…/login` -> `…/<action>`).
pub(crate) fn auth_url(config: &str, action: &str) -> Option<String> {
    let value: serde_json::Value = serde_json::from_str(config).ok()?;
    let login = value.get("login")?.as_str()?;
    login
        .strip_suffix("/login")
        .map(|base| format!("{base}/{action}"))
}

/// L'adresse est-elle sur une origine permise ? Un jeton ne part QUE vers un serveur configuré.
pub(crate) fn allowed(raw: &str, origins: &[String]) -> Result<url::Url, String> {
    let url = url::Url::parse(raw)
        .map_err(|_| format!("adresse refusée : « {raw} » n'est pas absolue"))?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err(format!(
            "adresse refusée : le schéma « {} » n'est pas du réseau",
            url.scheme()
        ));
    }
    let origin = url.origin().ascii_serialization();
    if origins.iter().any(|o| *o == origin) {
        Ok(url)
    } else {
        Err(format!(
            "adresse refusée : {origin} n'est pas le serveur de cette application"
        ))
    }
}

/// Ce qu'une connexion ou un renouvellement rend : `{access_token, refresh_token}`.
pub(crate) fn parse_tokens(body: &str) -> Result<Tokens, String> {
    let value: serde_json::Value = serde_json::from_str(body)
        .map_err(|_| "réponse illisible du serveur d'authentification".to_string())?;
    let text = |key: &str| {
        value
            .get(key)
            .and_then(serde_json::Value::as_str)
            .unwrap_or_default()
            .to_string()
    };
    let tokens = Tokens {
        access: text("access_token"),
        refresh: text("refresh_token"),
    };
    tokens.check()?;
    Ok(tokens)
}

/// Retire d'un corps de réponse tout ce qui est un jeton, à quelque profondeur que ce soit.
pub(crate) fn strip_tokens(value: &mut serde_json::Value) {
    const SECRETS: [&str; 4] = ["access_token", "refresh_token", "token", "id_token"];
    match value {
        serde_json::Value::Object(map) => {
            map.retain(|key, _| !SECRETS.contains(&key.as_str()));
            for (_, v) in map.iter_mut() {
                strip_tokens(v);
            }
        }
        serde_json::Value::Array(items) => items.iter_mut().for_each(strip_tokens),
        _ => {}
    }
}

/// Un échec, dit comme le SERVEUR le dit : un statut, un code reconnaissable et un message explicite.
#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub(crate) struct Failure {
    pub status: u16,
    pub code: String,
    pub message: String,
}

impl Failure {
    pub(crate) fn local(code: &str, message: impl Into<String>) -> Self {
        Self {
            status: 0,
            code: code.to_string(),
            message: message.into(),
        }
    }

    /// L'échec que décrit une réponse du serveur, pour les formes de l'API, xauth et xlicense.
    pub(crate) fn from_body(status: u16, body: &str) -> Self {
        let value: serde_json::Value =
            serde_json::from_str(body).unwrap_or(serde_json::Value::Null);
        let text = |v: &serde_json::Value, key: &str| {
            v.get(key)
                .and_then(serde_json::Value::as_str)
                .map(str::to_string)
        };
        if let Some(detail) = value.get("detail") {
            if let Some(message) = text(detail, "msg").or_else(|| text(detail, "message")) {
                return Self {
                    status,
                    code: text(detail, "code").unwrap_or_else(|| format!("http_{status}")),
                    message,
                };
            }
            if let Some(message) = detail.as_str() {
                return Self {
                    status,
                    code: format!("http_{status}"),
                    message: message.to_string(),
                };
            }
        }
        if let (Some(code), Some(message)) = (text(&value, "error"), text(&value, "message")) {
            return Self {
                status,
                code,
                message,
            };
        }
        let fallback = body.trim();
        let message = if !fallback.is_empty() && fallback.len() <= 300 && value.is_null() {
            fallback.to_string()
        } else {
            format!("Le serveur a refusé la demande (statut {status})")
        };
        Self {
            status,
            code: format!("http_{status}"),
            message,
        }
    }
}

impl From<String> for Failure {
    fn from(message: String) -> Self {
        Self::local("desktop_refused", message)
    }
}

/// Ce qu'une réponse d'authentification laisse derrière elle quand la session n'est pas encore ouverte.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub(crate) struct Pending {
    pub refresh: String,
    pub mfa: String,
}

/// Ce qu'une réponse d'authentification signifie pour la session.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Outcome {
    Opened(Tokens),
    Waiting(Pending),
    Nothing,
}

/// Interprète les réponses xauth dans l'ordre attendu par le parcours de connexion.
pub(crate) fn outcome_of(body: &serde_json::Value) -> Outcome {
    let text = |key: &str| {
        body.get(key)
            .and_then(serde_json::Value::as_str)
            .unwrap_or_default()
            .to_string()
    };
    let flag = |key: &str| {
        body.get(key)
            .and_then(serde_json::Value::as_bool)
            .unwrap_or(false)
    };
    if flag("password_change_required") {
        return Outcome::Nothing;
    }
    let choices = body
        .get("tenants")
        .and_then(serde_json::Value::as_array)
        .map(|t| !t.is_empty())
        .unwrap_or(false);
    if choices && text("tenant_id").is_empty() {
        return Outcome::Waiting(Pending {
            refresh: text("refresh_token"),
            mfa: String::new(),
        });
    }
    if flag("mfa_required") {
        return Outcome::Waiting(Pending {
            refresh: text("refresh_token"),
            mfa: text("mfa_token"),
        });
    }
    match (Tokens {
        access: text("access_token"),
        refresh: text("refresh_token"),
    }) {
        t if t.check().is_ok() => Outcome::Opened(t),
        _ => Outcome::Nothing,
    }
}
