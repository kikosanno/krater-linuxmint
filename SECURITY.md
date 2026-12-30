# Security

Krater is provided as is and is not actively maintained. Do not expect security fixes. Please do not report Krater problems to the authors of Caldera or Basalt.

- The server listens on `127.0.0.1` only and has no password by default. Set an API key before you open it to a network.
- Saved conversations in `conversations/` are not encrypted.
- Load `.basalt` packs only from sources you trust. `krater/models.py` pins versions and checks SHA-256.
- Optional **Krater Studio** (`krater/studio/`) also listens strictly on `127.0.0.1:8090` with per-boot CSRF token and `Origin` checks; its Native Agent Mode executes file edits and shell commands inside your chosen workspace folder as your local user account, so keep backups/git commits (especially when running uncensored models).

If a flaw is also in [Caldera](https://github.com/yassinsolim/caldera), report it there, reproduced with Caldera itself.
