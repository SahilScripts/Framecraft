#!/bin/sh
cd "$(dirname "$0")" || exit 1
./run.sh --open
status=$?
if [ "$status" -ne 0 ]; then
    printf '\nFramecraft could not start. See README.md for setup. Press Return to close. '
    read -r response
fi
exit "$status"
