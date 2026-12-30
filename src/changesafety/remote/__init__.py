"""Remote workers over gRPC."""

import os

# Child processes here always exec immediately, so gRPC's fork handlers only add noise.
os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "0")
