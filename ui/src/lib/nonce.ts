/** Un nonce aléatoire : `app_state` d'une connexion OAuth, lignée d'une session. Sans `crypto`, on retombe sur le temps + le hasard. */
export function randomState(): string {
  try {
    const bytes = new Uint8Array(16)
    crypto.getRandomValues(bytes)
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  } catch {
    return `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`
  }
}
