"""Who may approve refunds and publish policies, and how they sign in.

Approvers sign in with HTTP Basic: a name and a long random token. Only a hash of
the token is stored. The list comes from the APPROVERS setting, which
app/setup_db.py writes into the database.
"""

import hashlib
import hmac
from dataclasses import dataclass
from typing import get_args

from fastapi import Depends, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app import db
from app.schemas import Tenant

BRANDS = get_args(Tenant)
MIN_TOKEN_LENGTH = 16

basic_auth = HTTPBasic()


@dataclass(frozen=True)
class Approver:
    name: str
    brands: list[str]
    is_admin: bool
    csrf_token: str  # put in the page's forms, so another site cannot submit them


def token_hash(token: str) -> str:
    # A plain hash is enough for a long random token; slow hashes are for passwords.
    return hashlib.sha256(token.encode()).hexdigest()


def parse_approvers(spec: str) -> list[tuple[str, str, list[str], bool]]:
    """`name:token:brand,brand[:admin]`, several separated by ";".

    Returns (name, token, brands, is_admin). Error messages never quote the
    setting, because it holds the tokens.
    """
    approvers = []
    for number, entry in enumerate((e.strip() for e in spec.split(";") if e.strip()), start=1):
        parts = [part.strip() for part in entry.split(":")]
        if len(parts) not in (3, 4) or parts[3:] not in ([], ["admin"]):
            raise ValueError(f"APPROVERS entry {number} is not name:token:brand,brand[:admin]")
        name, token, brands = parts[0], parts[1], [b.strip() for b in parts[2].split(",") if b.strip()]
        if not name or len(token) < MIN_TOKEN_LENGTH:
            raise ValueError(f"APPROVERS entry {number} needs a name and a token of {MIN_TOKEN_LENGTH}+ characters")
        if not brands or set(brands) - set(BRANDS):
            raise ValueError(f"APPROVERS entry {number} needs brands from: {', '.join(BRANDS)}")
        approvers.append((name, token, brands, len(parts) == 4))
    return approvers


def current_approver(credentials: HTTPBasicCredentials = Depends(basic_auth)) -> Approver:
    if db.ops_pool is None:
        raise HTTPException(503, "No database is configured")
    with db.ops_session() as conn:
        row = conn.execute(
            "SELECT token_hash, brands, is_admin FROM approvers WHERE name = %s", (credentials.username,)
        ).fetchone()
    # compare_digest takes the same time however much of the hash is right.
    if not row or not hmac.compare_digest(token_hash(credentials.password), row["token_hash"]):
        raise HTTPException(401, "Wrong name or token", headers={"WWW-Authenticate": "Basic"})
    csrf = hmac.new(row["token_hash"].encode(), b"csrf", hashlib.sha256).hexdigest()
    return Approver(credentials.username, row["brands"], row["is_admin"], csrf)
