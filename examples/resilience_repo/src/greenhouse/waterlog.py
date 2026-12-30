from greenhouse.kv import Unavailable, command

# Append only if this key has not been seen, in one atomic step.
APPEND_ONCE = (
    "if redis.call('SADD', 'seen', ARGV[1]) == 1 then "
    "redis.call('RPUSH', 'waterings', ARGV[1]) end return 1"
)


def record(key):
    for _ in range(3):
        try:
            command("store", "EVAL", APPEND_ONCE, 0, key)
            return True
        except Unavailable:
            continue
    return False
