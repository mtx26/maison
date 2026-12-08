#!/bin/sh
# Create the eleven Swarm secrets of the stack (coachbox's mailbox password and Lia's tokens included) on the
# server, over SSH.
#   sh deploy/push_secrets.sh <ssh-host>
# Values come from deploy/secrets/swarm/ (python deploy/make_swarm_secrets.py) and travel only
# through SSH stdin: never printed, never in a command line. Existing secrets are kept (Swarm
# secrets are immutable: delete one first to replace it).
set -eu
HOST=${1:?usage: sh deploy/push_secrets.sh <ssh-host>}
DIR=$(dirname "$0")/secrets/swarm
NAMES="tempo_owner_db_password tempo_owner_database_url tempo_api_token tempo_calendar_token
tempo_bmc_partner_key tempo_gcp_credentials coachbox_imap_password tempo_lia_token lia_ha_token lia_coachbox_token coachbox_ha_token"
for name in $NAMES; do
  [ -s "$DIR/$name" ] || { echo "missing $DIR/$name: run python deploy/make_swarm_secrets.py"; exit 1; }
done
for name in $NAMES; do
  if ssh "$HOST" docker secret inspect "$name" >/dev/null 2>&1; then
    echo "kept    $name (already on the server)"
  else
    ssh "$HOST" docker secret create "$name" - <"$DIR/$name" >/dev/null
    echo "created $name"
  fi
done
echo "secrets on $HOST: $(ssh "$HOST" docker secret ls --format '{{.Name}}' | grep -cxF "$(echo $NAMES | tr ' ' '\n')")/10"
