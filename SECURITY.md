# Security

AuditMyAgent records prompts, agent reasoning and tool inputs, so we take reports seriously.

Please don't open a public issue for a vulnerability. Email adi@shap-lab.com with steps to reproduce and the impact you expect. We aim to acknowledge reports within a few days and to keep you updated while we fix them.

In scope:

- Secrets or credentials reaching the local log or the AuditMyAgent service despite redaction
- The plugin blocking, slowing or breaking the agent it records
- Anything that lets one AuditMyAgent org see another org's data
