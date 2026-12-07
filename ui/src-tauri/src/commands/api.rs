use tauri::State;

use crate::app::Desktop;
use crate::network::{send, ApiCall, ApiReply};
use crate::session::Failure;

/// Le processus renouvelle une fois après un 401, puis rejoue la requête.
#[tauri::command]
pub(crate) async fn api_request(
    state: State<'_, Desktop>,
    call: ApiCall,
) -> Result<ApiReply, Failure> {
    let token = state.session.tokens().map(|t| t.access);
    let first = send(&state.origins, &call, token.as_deref()).await?;
    if first.status != 401 || token.is_none() {
        return Ok(first);
    }
    match super::auth::renew(&state).await {
        Ok(_) => {
            let fresh = state.session.tokens().map(|t| t.access);
            send(&state.origins, &call, fresh.as_deref()).await
        }
        Err(_) => Ok(first),
    }
}
