#!/bin/sh
# Regenerate the Python bindings for the worker protocol.
set -e
cd "$(dirname "$0")/.."
python -m grpc_tools.protoc -I src \
  --python_out=src --grpc_python_out=src \
  src/changesafety/remote/worker.proto
