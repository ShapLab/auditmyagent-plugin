---
description: Sign in to AuditMyAgent (or sign up) with a code sent to your email
argument-hint: "[email]"
allowed-tools: mcp__plugin_auditmyagent_auditmyagent__sign_in, mcp__plugin_auditmyagent_auditmyagent__verify_code, mcp__plugin_auditmyagent_auditmyagent__whoami
---

Sign the user in to AuditMyAgent so their sessions upload to their team's dashboard.

1. Call `whoami`. If they're already signed in, say as whom and in which org, and stop unless they asked to switch accounts.
2. Use this email if one was given: $ARGUMENTS. Otherwise ask which email to use (work or personal; a work email joins their team's org if it's open to their domain).
3. Call `sign_in` with that email, then ask the user for the 6-digit code from the email.
4. Call `verify_code` with the code. If it lists several orgs, ask which one and call it again with `org_id`.
5. Confirm the email and org in one or two sentences. Never ask for, show or repeat an API key: `verify_code` saves it on this machine.
