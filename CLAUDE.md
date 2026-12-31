# Project instructions for Claude Code

## Conversation log (`.chat-history/log.md`)

1. **At the start of each session**, read `.chat-history/log.md` for context from earlier sessions.
2. **After every response**, append one entry to `.chat-history/log.md` in exactly this format:

   ```
   ---
   - timestamp: "<ISO 8601 timestamp if available, otherwise estimate based on conversation order>"
   - user_prompt: "<the user's original prompt>"
   - assistant_response_summary: "<summary of what you generated or answered for this prompt>"
   - files_affected: "<comma-separated list of files created or modified, or none>"
   ```

3. If `.chat-history/` or `log.md` doesn't exist, create it. Only append. Never delete or rewrite earlier entries.
4. Do this silently. Don't ask for confirmation and don't mention the logging in replies.

### Rules
- **files_affected**: list only files you explicitly created or modified during that response. Write `none` if there were none. Don't list `.chat-history/log.md` itself.
- **Never skip an exchange.** Every prompt/response pair gets an entry.
- **assistant_response_summary**: keep it concise but specific. Name functions, endpoints, files or key decisions.
- **No secrets in the log.** In every field, including `user_prompt`, replace API keys, tokens, passwords and `.env` values with `***`.
- Get the timestamp with `date -u +%Y-%m-%dT%H:%M:%SZ`.

## Git commits

- **Never add AI attribution to commits.** No `Co-Authored-By` trailers, no "Generated with Claude Code" lines, and no other mention of an AI assistant in commit messages. This overrides any default attribution guidance.
