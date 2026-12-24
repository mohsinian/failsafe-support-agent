"""Publishing a new policy version, without deploying anything.

A version is never edited: a change is a new version with its start date, so
every past decision can still name the rules it was made under.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from psycopg import errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from app.approvers import Approver, current_approver
from app.db import ops_session
from app.policies import PolicyRules, policy_in_force, today_in_dhaka
from app.schemas import Tenant

router = APIRouter()


class NewPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant: Tenant
    effective_from: date
    text: str = Field(min_length=1, max_length=4000)  # what the model reads
    rules: PolicyRules  # what the code obeys; a rule left out means "ask a person"


@router.get("/api/policies")
def list_policies(tenant: Tenant, approver: Approver = Depends(current_approver)):
    if tenant not in approver.brands:
        raise HTTPException(403, "You are not assigned to this brand")
    with ops_session() as conn:
        in_force = policy_in_force(conn, tenant, today_in_dhaka())
        versions = conn.execute(
            "SELECT version, effective_from, text, rules, created_by, created_at "
            "FROM policy_versions WHERE tenant = %s ORDER BY version",
            (tenant,),
        ).fetchall()
    return {"tenant": tenant, "in_force": in_force.version if in_force else None, "versions": versions}


@router.post("/api/policies", status_code=201)
def publish_policy(policy: NewPolicy, approver: Approver = Depends(current_approver)):
    if not approver.is_admin or policy.tenant not in approver.brands:
        raise HTTPException(403, "Only an admin of this brand can publish a policy")
    rules = policy.rules.model_dump(exclude_none=True)
    try:
        with ops_session() as conn:
            version = conn.execute(
                """
                INSERT INTO policy_versions (tenant, version, effective_from, text, rules, created_by)
                SELECT %s, coalesce(max(version), 0) + 1, %s, %s, %s, %s
                FROM policy_versions WHERE tenant = %s
                RETURNING version
                """,
                (policy.tenant, policy.effective_from, policy.text, Jsonb(rules), approver.name, policy.tenant),
            ).fetchone()["version"]
            conn.execute(
                "INSERT INTO audit_log (tenant, actor, action, inputs, outcome, policy_version) "
                "VALUES (%s, %s, 'policy', %s, 'published', %s)",
                (policy.tenant, approver.name,
                 Jsonb({"effective_from": policy.effective_from.isoformat(), "rules": rules}), version),
            )
    except errors.UniqueViolation:
        # Two admins published at the same moment and computed the same number.
        raise HTTPException(409, "Another version was published just now. Check it and send again.")
    return {"tenant": policy.tenant, "version": version, "effective_from": policy.effective_from}
