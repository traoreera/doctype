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

/// Le repli : la mémoire du processus. La session part à la fermeture. `Clone` partage le MÊME magasin —
/// c'est ce qui permet aux tests de brancher deux coffres sur un seul stockage.
#[derive(Clone, Default)]
pub(crate) struct Memory(std::sync::Arc<Mutex<HashMap<String, String>>>);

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
    /// Les jetons, lus UNE fois à l'ouverture : le trousseau est un aller-retour D-Bus (Secret Service) et `load()`
    /// est appelé à CHAQUE requête d'API — sans ce cache, chaque appel paierait la lecture. `save`/`clear` tiennent
    /// le cache à jour ; personne d'autre que CE processus n'écrit dans le compte (instance unique).
    cache: Mutex<Option<Tokens>>,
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

/// La lecture brute, partagée par les deux constructeurs (le cache naît avec le coffre).
fn read(backend: &dyn Backend, account: &str) -> Option<Tokens> {
    let raw = backend.read(account)?;
    serde_json::from_str(&raw).ok()
}

impl Secrets {
    /// Ouvre le trousseau pour cette origine, ou retombe en mémoire s'il ne répond pas.
    pub(crate) fn open(account: &str) -> Self {
        if answers(&Keyring) {
            Self {
                cache: Mutex::new(read(&Keyring, account)),
                backend: Box::new(Keyring),
                account: account.to_string(),
                available: true,
            }
        } else {
            Self {
                cache: Mutex::new(None),
                backend: Box::new(Memory::default()),
                account: account.to_string(),
                available: false,
            }
        }
    }

    #[cfg(test)]
    pub(crate) fn with_backend(backend: Box<dyn Backend>, account: &str, available: bool) -> Self {
        Self {
            cache: Mutex::new(read(&*backend, account)),
            backend,
            account: account.to_string(),
            available,
        }
    }

    pub(crate) fn load(&self) -> Option<Tokens> {
        self.cache.lock().expect("jetons").clone()
    }

    pub(crate) fn save(&self, tokens: &Tokens) -> Result<(), String> {
        tokens.check()?;
        let raw = serde_json::to_string(tokens).map_err(|e| e.to_string())?;
        self.backend.write(&self.account, &raw)?;
        // Le trousseau a accepté : le cache suit. Un échec laisse l'ANCIEN jeton — le coffre n'a rien changé.
        *self.cache.lock().expect("jetons") = Some(tokens.clone());
        Ok(())
    }

    pub(crate) fn clear(&self) {
        self.backend.clear(&self.account);
        *self.cache.lock().expect("jetons") = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
        let store = Memory::default();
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

    /// Un backend qui compte ses lectures : `load()` ne doit plus le soliciter après l'ouverture.
    struct Counting {
        inner: Memory,
        reads: std::sync::Arc<std::sync::atomic::AtomicUsize>,
    }

    impl Backend for Counting {
        fn read(&self, account: &str) -> Option<String> {
            self.reads.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            self.inner.read(account)
        }
        fn write(&self, account: &str, value: &str) -> Result<(), String> {
            self.inner.write(account, value)
        }
        fn clear(&self, account: &str) {
            self.inner.clear(account)
        }
    }

    #[test]
    fn les_jetons_ne_se_relisent_pas_du_trousseau_a_chaque_appel() {
        let reads = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let counting = Counting {
            inner: Memory::default(),
            reads: reads.clone(),
        };
        // Une session déjà enregistrée : le coffre la lit UNE fois, à sa naissance.
        counting
            .write(
                "https://erp.example",
                &serde_json::to_string(&Tokens {
                    access: "a.b.c".into(),
                    refresh: "r".into(),
                })
                .unwrap(),
            )
            .unwrap();
        let secrets = Secrets::with_backend(Box::new(counting), "https://erp.example", true);
        assert_eq!(
            reads.load(std::sync::atomic::Ordering::Relaxed),
            1,
            "une lecture à l'ouverture du coffre"
        );
        for _ in 0..10 {
            assert!(secrets.load().is_some());
        }
        assert_eq!(
            reads.load(std::sync::atomic::Ordering::Relaxed),
            1,
            "les appels suivants doivent venir du cache, pas du trousseau"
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
