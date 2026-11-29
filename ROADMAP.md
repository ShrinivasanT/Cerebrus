# Roadmap

What comes after v1. Everything below plugs in through the existing `Connector` and `ChannelAdapter` interfaces, with no changes to the core.

## Launch

- Security review of the control plane, agent and ingestion paths
- Scheduled Postgres and MinIO backups, with a tested restore
- One-command setup script for a fresh host
- Pilot with one team, fix what they find, then tag a release

**Done when:** the pilot team signs off.

## More plug-ins

- **Connectors:** Slack, GitHub (as a data source, not only a tool)
- **Channels:** WhatsApp (the linking flow already allows for it), Slack, Teams
