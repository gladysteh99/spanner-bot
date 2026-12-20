#!/usr/bin/env bash
# Print the structure of a decrypted WhatsApp msgstore.db plus counts only.
# No message text, names or phone numbers are printed, so the output is safe to share.
#
# Usage: bash scripts/db_check.sh /path/to/msgstore.db [/path/to/voice-folder]
set -u
DB="${1:?usage: db_check.sh /path/to/msgstore.db [voice-folder]}"
VOICE="${2:-}"
q() { sqlite3 -readonly "$DB" "$1" 2>&1; }

echo "### columns"
for t in message chat jid jid_map message_media transcription_segment audio_data message_text message_quoted; do
  echo "-- $t ($(q "SELECT COUNT(*) FROM $t;") rows)"
  q "PRAGMA table_info($t);" | cut -d'|' -f2,3 | tr '\n' ' '
  echo
done

echo
echo "### message_type counts (type|n)"
q "SELECT message_type, COUNT(*) FROM message GROUP BY 1 ORDER BY 2 DESC LIMIT 15;"

echo
echo "### from_me counts (0=customer, 1=owner)"
q "SELECT from_me, COUNT(*) FROM message GROUP BY 1;"

echo
echo "### date range"
q "SELECT date(MIN(timestamp)/1000,'unixepoch'), date(MAX(timestamp)/1000,'unixepoch') FROM message WHERE timestamp > 0;"

echo
echo "### chats: total | 1-to-1 | groups"
q "SELECT COUNT(*),
          SUM(j.server = 's.whatsapp.net' OR j.server = 'lid'),
          SUM(j.server = 'g.us')
   FROM chat c JOIN jid j ON c.jid_row_id = j._id;"

echo
echo "### media folders (folder|n) - folder names only, no file names"
q "SELECT rtrim(file_path, replace(file_path, '/', '')), COUNT(*)
   FROM message_media WHERE file_path IS NOT NULL
   GROUP BY 1;" | sed -E 's#/[0-9]{6}/#/<week>/#' \
  | awk -F'|' '{n[$1]+=$2} END {for (f in n) print n[f] " | " f}' | sort -rn | head

echo
echo "### voice notes: in db | with file_path | already transcribed by WhatsApp"
q "SELECT COUNT(*),
          SUM(mm.file_path IS NOT NULL),
          (SELECT COUNT(DISTINCT message_row_id) FROM transcription_segment)
   FROM message m JOIN message_media mm ON mm.message_row_id = m._id
   WHERE mm.file_path LIKE '%.opus';"

if [ -n "$VOICE" ]; then
  echo
  echo "### voice folder: .opus files on disk | matched to db by file name"
  DISK=$(mktemp); DBF=$(mktemp)
  find "$VOICE" -name '*.opus' -exec basename {} \; | sort -u > "$DISK"
  q "SELECT DISTINCT replace(file_path, rtrim(file_path, replace(file_path, '/', '')), '')
     FROM message_media WHERE file_path LIKE '%.opus';" | sort -u > "$DBF"
  echo "$(wc -l < "$DISK" | tr -d ' ') | $(comm -12 "$DISK" "$DBF" | wc -l | tr -d ' ')"
  rm -f "$DISK" "$DBF"
fi
