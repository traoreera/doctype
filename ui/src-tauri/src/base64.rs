//! Base64 et base64url, sans dépendance : le standard paddé pour les corps et fichiers (`network.rs`),
//! la variante URL sans remplissage pour les charges utiles JWT (`session/tokens.rs`, et les tests qui
//! fabriquent un jeton). Une seule implémentation pour les quatre usages.

const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const TABLE_URL: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";

fn encode_with(table: &[u8; 64], bytes: &[u8], pad: bool) -> String {
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b = [
            chunk[0],
            *chunk.get(1).unwrap_or(&0),
            *chunk.get(2).unwrap_or(&0),
        ];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | b[2] as u32;
        for i in 0..4 {
            out.push(if i <= chunk.len() || !pad {
                table[((n >> (18 - 6 * i)) & 63) as usize] as char
            } else {
                '='
            });
        }
    }
    if !pad {
        out.truncate(bytes.len().div_ceil(3) * 4 - (3 - bytes.len() % 3) % 3);
    }
    out
}

/// Base64 standard, avec remplissage (`=`) — les corps de réponse et les fichiers téléversés.
pub(crate) fn encode(bytes: &[u8]) -> String {
    encode_with(TABLE, bytes, true)
}

/// Base64url sans remplissage, tel qu'un JWT l'écrit — les tests s'en servent pour fabriquer un jeton.
#[cfg(test)]
pub(crate) fn encode_url(bytes: &[u8]) -> String {
    encode_with(TABLE_URL, bytes, false)
}

/// Décode un base64 standard. Strict : longueur multiple de 4, `=` seulement en queue — un corps
/// illisible ne doit pas passer pour un fichier.
pub(crate) fn decode(encoded: &str) -> Result<Vec<u8>, String> {
    if encoded.len() % 4 != 0 {
        return Err("réponse illisible".into());
    }
    let padding = encoded.bytes().rev().take_while(|&c| c == b'=').count();
    if padding > 2 || encoded[..encoded.len() - padding].contains('=') {
        return Err("réponse illisible".into());
    }
    decode_lenient(TABLE, &encoded[..encoded.len() - padding])
}

/// Le corps décodé en texte : une réponse JSON ou un message d'erreur. Non UTF-8 = illisible.
pub(crate) fn decode_text(encoded: &str) -> Result<String, String> {
    String::from_utf8(decode(encoded)?).map_err(|_| "réponse non textuelle".to_string())
}

/// Décode un base64url sans remplissage (un JWT n'en porte pas). `None` au premier caractère inconnu.
pub(crate) fn decode_url(input: &str) -> Option<Vec<u8>> {
    decode_lenient(TABLE_URL, input).ok()
}

/// Le cœur commun : alphabet `table`, bits accumulés par groupes de 6. `=` n'y a sa place que si l'appelant
/// l'a déjà ôté (le standard paddé) — dans l'alphabet url il est un caractère inconnu, donc un échec.
fn decode_lenient(table: &[u8; 64], encoded: &str) -> Result<Vec<u8>, String> {
    let (mut acc, mut bits, mut out) = (0u32, 0u32, Vec::new());
    for c in encoded.bytes() {
        let value = table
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn les_quatre_formes_se_rendent() {
        assert_eq!(encode(b"contenu"), "Y29udGVudQ==");
        assert_eq!(decode("Y29udGVudQ==").unwrap(), b"contenu");
        assert_eq!(encode_url(b"{\"sub\":\"a\"}"), "eyJzdWIiOiJhIn0");
        assert_eq!(
            decode_url("eyJzdWIiOiJhIn0").unwrap(),
            b"{\"sub\":\"a\"}"
        );
        assert_eq!(decode("AP8B").unwrap(), [0, 255, 1]);
    }

    #[test]
    fn le_standard_reste_strict_et_le_jwt_ne_lest_pas() {
        assert!(decode("Y29udGVudQ=").is_err(), "remplissage incomplet refusé");
        assert!(decode("Y29=uZGVudQ==").is_err(), "`=` au milieu refusé");
        assert_eq!(decode_url("a=b"), None, "`=` n'est pas dans l'alphabet url");
        assert_eq!(decode_url("!!!"), None);
    }
}
