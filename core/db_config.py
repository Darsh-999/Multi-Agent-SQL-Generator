import re

DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "dbname": "",
    "user": "",
    "password": "",
}


def set_config(host: str, port: int, dbname: str, user: str, password: str) -> None:
    """Updates DB_CONFIG in-place so all modules that imported it see the new values."""
    DB_CONFIG.update(
        host=host, port=int(port), dbname=dbname, user=user, password=password
    )


def get_cache_key() -> str:
    """
    Builds a filesystem-safe cache key from DB host + port + dbname.
    Used as the prefix for all cache files related to this database.
    """
    raw = f"{DB_CONFIG['host']}_{DB_CONFIG['port']}_{DB_CONFIG['dbname']}"
    return re.sub(r"[^\w\-]", "_", raw)
