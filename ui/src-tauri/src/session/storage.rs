//! Backends de stockage des jetons : trousseau système et repli mémoire.

use std::collections::HashMap;
use std::sync::Mutex;

use super::tokens::Tokens;

/// Le nom sous lequel l'application range ses secrets dans le trousseau.
const SERVICE: &str = "xcore-doctype-desk";

/// Où les jetons sont réellement rangés. Le repli mémoire est annoncé comme tel.
pub(crate) trait Backend: Send + Sync {
    fn read(&self, account: &str) -> Option<String>;
    fn write(&self, account: &str, value: &str) -> Result<(), String>;
    fn clear(&self, account: &str);
}

/// Le trousseau de l'OS.
pub(crate) struct Keyring;

impl Backend for Keyring {
    fn read(&self, account: &str) -> Option<String> {
        keyring::Entry::new(SERVICE, account)
            .ok()?
            .get_password()
            .ok()
    }

    fn write(&self, account: &str, value: &str) -> Result<(), String> {
        keyring::Entry::new(SERVICE, account)
            .map_err(|e| e.to_string())?
            .set_password(value)
            .map_err(|e| e.to_string())
    }

    fn clear(&self, account: &str) {
        if let Ok(entry) = keyring::Entry::new(SERVICE, account) {
            let _ = entry.delete_credential();
        }
    }
}

/// Le repli : la mémoire du processus. La session part à la fermeture.
#[derive(Default)]
pub(crate) struct Memory(Mutex<HashMap<String, String>>);

impl Backend for Memory {
    fn read(&self, account: &str) -> Option<String> {
        self.0.lock().expect("coffre").get(account).cloned()
    }

    fn write(&self, account: &str, value: &str) -> Result<(), String> {
        self.0
            .lock()
            .expect("coffre")
            .insert(account.to_string(), value.to_string());
        Ok(())
    }

    fn clear(&self, account: &str) {
        self.0.lock().expect("coffre").remove(account);
    }
}

pub(crate) struct Secrets {
    backend: Box<dyn Backend>,
    /// L'origine du serveur : le compte sous lequel le trousseau range cette session.
    account: String,
    /// Le trousseau de l'OS répond-il ? Faux = repli mémoire, et le Desk l'annonce.
    pub available: bool,
}

/// Le compte de la SONDE d'ouverture : jamais celui d'une session (qui est l'origine d'un serveur, `https://…`).
///
/// La sonde écrit puis supprime. Sur le compte des jetons, elle remplaçait ce que le trousseau tenait par une valeur
/// vide, puis la supprimait : la session enregistrée ne survivait pas au lancement suivant.
const PROBE_ACCOUNT: &str = "__sonde__";

/// Le trousseau répond-il ? On ÉCRIT pour s'en assurer : sous Linux, construire une entrée réussit même sans Secret
/// Service, et l'échec n'apparaîtrait qu'à la connexion. Ne touche qu'au compte de la sonde.
fn answers(backend: &dyn Backend) -> bool {
    let answered = backend.write(PROBE_ACCOUNT, "").is_ok();
    backend.clear(PROBE_ACCOUNT);
    answered
}

impl Secrets {
    /// Ouvre le trousseau pour cette origine, ou retombe en mémoire s'il ne répond pas.
    pub(crate) fn open(account: &str) -> Self {
        if answers(&Keyring) {
            Self {
                backend: Box::new(Keyring),
                account: account.to_string(),
                available: true,
            }
        } else {
            Self {
                backend: Box::new(Memory::default()),
                account: account.to_string(),
                available: false,
            }
        }
    }

    #[cfg(test)]
    pub(crate) fn with_backend(backend: Box<dyn Backend>, account: &str, available: bool) -> Self {
        Self {
            backend,
            account: account.to_string(),
            available,
        }
    }

    pub(crate) fn load(&self) -> Option<Tokens> {
        let raw = self.backend.read(&self.account)?;
        serde_json::from_str(&raw).ok()
    }

    pub(crate) fn save(&self, tokens: &Tokens) -> Result<(), String> {
        tokens.check()?;
        let raw = serde_json::to_string(tokens).map_err(|e| e.to_string())?;
        self.backend.write(&self.account, &raw)
    }

    pub(crate) fn clear(&self) {
        self.backend.clear(&self.account);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Arc;

    /// Un MÊME magasin vu par plusieurs coffres : sans lui, le test ci-dessous ne prouverait rien (deux `Memory` séparés).
    #[derive(Clone, Default)]
    struct Shared(Arc<Memory>);

    impl Backend for Shared {
        fn read(&self, account: &str) -> Option<String> {
            self.0.read(account)
        }
        fn write(&self, account: &str, value: &str) -> Result<(), String> {
            self.0.write(account, value)
        }
        fn clear(&self, account: &str) {
            self.0.clear(account);
        }
    }

    /// Un trousseau qui ne répond pas (Linux sans Secret Service).
    struct Refuses;

    impl Backend for Refuses {
        fn read(&self, _: &str) -> Option<String> {
            None
        }
        fn write(&self, _: &str, _: &str) -> Result<(), String> {
            Err("aucun Secret Service".into())
        }
        fn clear(&self, _: &str) {}
    }

    #[test]
    fn sonder_le_trousseau_laisse_intacte_la_session_enregistree() {
        let store = Shared::default();
        let secrets = Secrets::with_backend(Box::new(store.clone()), "https://erp.example", true);
        let tokens = Tokens {
            access: "a.b.c".into(),
            refresh: "r".into(),
        };
        secrets.save(&tokens).unwrap();

        assert!(
            answers(&store),
            "un trousseau qui répond doit être déclaré disponible"
        );

        assert_eq!(
            secrets.load(),
            Some(tokens),
            "la sonde a effacé la session enregistrée"
        );
        assert_eq!(
            store.read(PROBE_ACCOUNT),
            None,
            "la sonde ne doit rien laisser"
        );
    }

    #[test]
    fn un_trousseau_qui_refuse_est_annonce_absent() {
        assert!(!answers(&Refuses));
    }

    #[test]
    fn le_compte_de_la_sonde_n_est_jamais_celui_d_une_session() {
        // Le compte d'une session est l'origine du serveur (`origin_of` : http ou https) : le nom de la sonde n'en est pas une.
        assert!(url::Url::parse(PROBE_ACCOUNT).is_err());
    }
}
