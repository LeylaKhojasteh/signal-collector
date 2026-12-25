# signal-collector

## Storage separation

New-message updates are stored in `live_messages` as first observations. Edits and
deletions are added to `live_events`; neither changes the first observation. History
backfill and reconciliation write to `history_messages`, with text and timestamp
differences recorded in `history_differences`. History never becomes a live message.
History and recovery have separate checkpoints.

Existing `messages`, `message_versions`, `sync_state`, and `live_state` tables are
preserved as legacy data. Their records can have mixed or unknown origins, so they
are not automatically copied into either new stream. The new history and recovery
checkpoints start independently, so the first collection can fetch messages again.
Schema additions run on the next collector or database-stats command.

A live observation is not proof of the original publication: it may already be
edited, or delivered late by Telethon update recovery. History cannot prove deletion
or reconstruct earlier content. Live reception and capacity depend on actual
Telegram access and require an independent production-scale test.

