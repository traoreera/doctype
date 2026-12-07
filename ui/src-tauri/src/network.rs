//! Transport HTTP tenu par le processus, avec contrôle d'origine et filtrage des cookies.

use std::collections::HashMap;

use crate::session::{self, Failure};

/// Une requête d'API. `Authorization` n'est jamais fourni par la page : le processus pose son propre jeton.
#[derive(serde::Deserialize)]
pub(crate) struct ApiCall {
    pub method: String,
    pub url: String,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    #[serde(default)]
    pub body: Option<String>,
    #[serde(default)]
    pub upload: Option<ApiUpload>,
}

#[derive(serde::Deserialize)]
pub(crate) struct ApiUpload {
    pub filename: String,
    pub content_type: String,
    pub content_base64: String,
}

#[derive(serde::Serialize)]
pub(crate) struct ApiReply {
    pub status: u16,
    pub headers: HashMap<String, String>,
    /// Le corps en base64 : une réponse peut contenir un PDF ou une pièce jointe.
    pub body: String,
}

const RESERVED: [&str; 2] = ["authorization", "cookie"];
const MAX_UPLOAD_BYTES: usize = 50 * 1024 * 1024;
const MAX_UPLOAD_BASE64_BYTES: usize = MAX_UPLOAD_BYTES.div_ceil(3) * 4;

fn http_client() -> &'static reqwest::Client {
    static CLIENT: std::sync::OnceLock<reqwest::Client> = std::sync::OnceLock::new();
    CLIENT.get_or_init(|| {
        reqwest::Client::builder()
            .use_rustls_tls()
            .build()
            .expect("client HTTP")
    })
}

fn base64_encode(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity((bytes.len() + 2) / 3 * 4);
    for chunk in bytes.chunks(3) {
        let b = [
            chunk[0],
            *chunk.get(1).unwrap_or(&0),
            *chunk.get(2).unwrap_or(&0),
        ];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
        for i in 0..4 {
            out.push(if i <= chunk.len() {
                TABLE[((n >> (18 - 6 * i)) & 63) as usize] as char
            } else {
                '='
            });
        }
    }
    out
}

fn base64_decode(encoded: &str) -> Result<Vec<u8>, String> {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    if encoded.len() % 4 != 0 {
        return Err("réponse illisible".into());
    }
    let padding = encoded.bytes().rev().take_while(|&c| c == b'=').count();
    if padding > 2 || encoded[..encoded.len() - padding].contains('=') {
        return Err("réponse illisible".into());
    }
    let (mut acc, mut bits, mut out) = (0u32, 0u32, Vec::new());
    for c in encoded.bytes().take(encoded.len() - padding) {
        let value = TABLE
            .iter()
            .position(|&t| t == c)
            .ok_or("réponse illisible")? as u32;
        acc = (acc << 6) | value;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((acc >> bits) as u8);
        }
    }
    Ok(out)
}

pub(crate) fn base64_decode_text(encoded: &str) -> Result<String, String> {
    String::from_utf8(base64_decode(encoded)?).map_err(|_| "réponse non textuelle".to_string())
}

fn response_headers(headers: &reqwest::header::HeaderMap) -> HashMap<String, String> {
    const PRIVATE: [&str; 2] = ["set-cookie", "set-cookie2"];
    headers
        .iter()
        .filter(|(k, _)| !PRIVATE.contains(&k.as_str()))
        .filter_map(|(k, v)| {
            v.to_str()
                .ok()
                .map(|v| (k.as_str().to_string(), v.to_string()))
        })
        .collect()
}

pub(crate) async fn send(
    origins: &[String],
    call: &ApiCall,
    token: Option<&str>,
) -> Result<ApiReply, Failure> {
    let url = session::allowed(&call.url, origins)?;
    let method = reqwest::Method::from_bytes(call.method.as_bytes())
        .map_err(|_| format!("méthode refusée : {}", call.method))?;
    let mut request = http_client().request(method, url);
    for (name, value) in &call.headers {
        if !RESERVED.contains(&name.to_ascii_lowercase().as_str()) {
            request = request.header(name, value);
        }
    }
    if let Some(bearer) = token {
        request = request.header("Authorization", format!("Bearer {bearer}"));
    }
    if call.upload.is_some() && call.body.is_some() {
        return Err(Failure::local(
            "invalid_request_body",
            "Une requête ne peut pas contenir un corps JSON et un fichier",
        ));
    }
    if let Some(upload) = &call.upload {
        if upload.content_base64.len() > MAX_UPLOAD_BASE64_BYTES {
            return Err(Failure {
                status: 413,
                code: "file_too_large".into(),
                message: "Fichier trop volumineux (maximum 50 Mo)".into(),
            });
        }
        let bytes = base64_decode(&upload.content_base64)
            .map_err(|_| Failure::local("invalid_upload", "Contenu de fichier illisible"))?;
        if bytes.len() > MAX_UPLOAD_BYTES {
            return Err(Failure {
                status: 413,
                code: "file_too_large".into(),
                message: "Fichier trop volumineux (maximum 50 Mo)".into(),
            });
        }
        let mut part = reqwest::multipart::Part::bytes(bytes).file_name(upload.filename.clone());
        if !upload.content_type.is_empty() {
            part = part
                .mime_str(&upload.content_type)
                .map_err(|_| Failure::local("invalid_upload_type", "Type de fichier refusé"))?;
        }
        request = request.multipart(reqwest::multipart::Form::new().part("file", part));
    } else if let Some(body) = &call.body {
        request = request.body(body.clone());
    }
    let response = request
        .send()
        .await
        .map_err(|e| format!("le serveur n'a pas répondu : {e}"))?;
    let status = response.status().as_u16();
    let headers = response_headers(response.headers());
    let bytes = response
        .bytes()
        .await
        .map_err(|e| format!("réponse interrompue : {e}"))?;
    Ok(ApiReply {
        status,
        headers,
        body: base64_encode(&bytes),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn les_cookies_d_authentification_ne_sont_pas_rendus_a_la_webview() {
        let mut headers = reqwest::header::HeaderMap::new();
        headers.append(
            "set-cookie",
            reqwest::header::HeaderValue::from_static("access_token=secret; HttpOnly"),
        );
        headers.append(
            "set-cookie2",
            reqwest::header::HeaderValue::from_static("refresh_token=secret"),
        );
        headers.append(
            "content-type",
            reqwest::header::HeaderValue::from_static("application/json"),
        );

        let forwarded = response_headers(&headers);
        assert!(!forwarded.contains_key("set-cookie"));
        assert!(!forwarded.contains_key("set-cookie2"));
        assert_eq!(
            forwarded.get("content-type").map(String::as_str),
            Some("application/json")
        );
    }

    #[test]
    fn les_octets_du_multipart_se_decodent_sans_perte() {
        assert_eq!(base64_decode("AP8B").unwrap(), [0, 255, 1]);
        assert_eq!(base64_decode_text("Y29udGVudQ==").unwrap(), "contenu");
        assert!(base64_decode("Y29udGVudQ=").is_err());
    }
}
