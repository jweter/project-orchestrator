"""Repository admission and lane rotation for the autonomous builder.

All Git probes retain the caller's fenced execution boundary.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from project_orchestrator.grant_lifecycle import grant_state_root, lifecycle_path_for_grant


def granted_repositories(path:Path,workspace_root:Path,contract_path:Path|None=None,
                         activation_path:Path|None=None,lifecycle_path:Path|None=None, *, run)->dict[str,str]:
    """Return repositories only when grant contract and all certified HEADs are still current."""
    try:
        payload=json.loads(path.read_text(encoding="utf-8"))
        contract=contract_path
        contract_bytes=contract.read_bytes()
        contract_digest=hashlib.sha256(contract_bytes).hexdigest()
        declared_products=json.loads(contract_bytes).get("products",{})
        activation=activation_path or (grant_state_root(path)/"hands-off-activation.json")
        activation_digest=hashlib.sha256(activation.read_bytes()).hexdigest()
    except (OSError,json.JSONDecodeError):
        return {}
    grant_id=payload.get("grant_id")
    lifecycle=lifecycle_path or lifecycle_path_for_grant(path)
    try:
        lifecycle_state=json.loads(lifecycle.read_text(encoding="utf-8")) if lifecycle.exists() else {"schema_version":1,"grants":{}}
        grants=lifecycle_state.get("grants",{})
    except (OSError,json.JSONDecodeError,TypeError):
        return {}
    unique_grant=path.parent.name=="hands-off-execution-grants"
    if (payload.get("schema_version") not in {4,5} or not isinstance(grant_id,str) or not grant_id
            or (unique_grant and grant_id not in grants)
            or (grant_id in grants and (not isinstance(grants[grant_id],dict) or grants[grant_id].get("state")!="ISSUED"))
            or payload.get("contract_sha256") != contract_digest
            or payload.get("activation_sha256") != activation_digest):
        return {}
    reserved=grants.get(grant_id)
    if reserved is not None:
        grant_repos={repo for value in payload.get("products",{}).values()
                     if isinstance(value,dict)
                     for repo in value.get("repositories",{})}
        if (reserved.get("execution_slice")!=payload.get("execution_slice")
                or set(reserved.get("authorized_repositories",[]))!=grant_repos):
            return {}
    allowed={}
    for product,value in payload.get("products",{}).items():
        repositories=value.get("repositories",{}) if isinstance(value,dict) else {}
        if (not repositories or product not in declared_products
                or set(repositories) != set(declared_products[product])):
            continue
        current=True
        for repo,expected in repositories.items():
            ws=workspace_root/repo.split("/",1)[-1]
            # Grants are certified against merged remote-main authority, not the
            # canonical checkout's current branch. Workers execute in isolated
            # worktrees and check out this exact SHA before mutation.
            head=run(["git","rev-parse","refs/remotes/origin/main"],ws) if ws.is_dir() else None
            if head is None or head.returncode or head.stdout.strip()!=expected:
                current=False
                break
        if current:
            allowed.update(repositories)
    return allowed


def select_repo(state_path:Path,eligible_products:set[str]|None=None,eligible_repos:set[str]|None=None, *, contract_products, portfolio_repositories, lane_capacity)->str|None:
    prior_repo=None
    prior_index=-1
    if state_path.exists():
        try:
            previous=json.loads(state_path.read_text(encoding="utf-8"))
            prior_repo=previous.get("last_repository")
            prior_index=int(previous.get("last_repo_index",-1))
        except Exception:
            prior_repo=None
            prior_index=-1
    if eligible_repos is not None:
        repo_universe=tuple(sorted(eligible_repos))
    elif eligible_products is None:
        repo_universe=portfolio_repositories()
    else:
        products=contract_products()
        allowed={repo for product in eligible_products for repo in products.get(product,())}
        repo_universe=tuple(repo for repo in portfolio_repositories() if repo in allowed)
    if not repo_universe:
        return None
    if prior_repo in repo_universe:
        prior=repo_universe.index(prior_repo)
    elif prior_repo is not None:
        prior=-1
    else:
        # One-way compatibility for state written before repository identity was persisted.
        prior=prior_index if 0<=prior_index<len(repo_universe) else -1
    for offset in range(1,len(repo_universe)+1):
        idx=(prior+offset)%len(repo_universe)
        repo=repo_universe[idx]
        if lane_capacity(repo)>0:
            return repo
    return None
