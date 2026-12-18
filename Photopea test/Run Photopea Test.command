#!/bin/sh
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
node batch.cjs
result=$?
if [ "$result" -ne 0 ]; then
    printf '\nPress Return to close. '
    read -r answer
fi
exit "$result"
