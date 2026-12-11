#!/bin/sh
RTD_ROOT=$(CDPATH='' cd "$(dirname "$0")" && pwd -P) || exit 1
RTD_ACTION=start
. "$RTD_ROOT/backend/macos-bootstrap.sh"
