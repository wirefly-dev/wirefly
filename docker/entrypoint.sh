#!/bin/sh
# Start Wirefly on the project mounted at /data.
# With WIREFLY_EXAMPLE=1, an empty /data is first seeded with the example project.
set -e

# Wirefly was BlueNode until 0.6: its BLUENODE_* variables still count (the runtime maps the others).
PROJECT="${WIREFLY_PROJECT:-${BLUENODE_PROJECT:-/data}}"
WIREFLY_EXAMPLE="${WIREFLY_EXAMPLE:-${BLUENODE_EXAMPLE:-0}}"
WIREFLY_PORT="${WIREFLY_PORT:-${BLUENODE_PORT:-1890}}"

# a project volume of BlueNode (bluenode.yaml) is not empty: never seed over it
if [ "$WIREFLY_EXAMPLE" = "1" ] && [ ! -f "$PROJECT/wirefly.yaml" ] && [ ! -f "$PROJECT/bluenode.yaml" ]; then
    echo "Wirefly: seeding $PROJECT with the example project"
    cp -r /app/examples/home/. "$PROJECT/"
fi

exec wirefly run "$PROJECT" --host 0.0.0.0 --port "$WIREFLY_PORT" "$@"
