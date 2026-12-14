"""Product Reality adapter interface (roadmap section 6: Product
Reality Engine; Phase 8: Product Reality Framework, first
deliverable).

"Iron God must become good at producing software, not merely green
test suites... Passing tests alone is insufficient for local
acceptance when Product Reality is required." Defines the
per-repository Product Reality adapter Protocol every repository
receives, plus the evidence vocabulary every real adapter (Knowledge
Engine, Rocksmith, Everward, VoiceStudio) reports against. A
HUMAN_DEBT category is a subjective evaluation that cannot be
automated -- it is never silently treated as passing. This module is
CONTRACT ONLY: a real evaluation requires the actual domain runtime
(Unreal Engine, an audio DSP pipeline, a real Rocksmith CDLC
generator, etc.), out of scope for this session, matching the
IG-042/IG-055 contract-only precedent. This module performs no
evaluation, file, or network operation itself.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Protocol, runtime_checkable

PASS = "PASS"
FAIL = "FAIL"
HUMAN_DEBT = "HUMAN_DEBT"

_NOT_IMPLEMENTED = (
    "Product Reality evaluation for {repository!r} is not implemented in "
    "this session; a real adapter requires the actual domain runtime (e.g. "
    "Unreal Engine, an audio DSP pipeline, a real CDLC generator), which is "
    "out of scope here."
)


@dataclass(frozen=True)
class EvidenceCategoryResult:
    category: str
    status: str
    detail: str


@dataclass(frozen=True)
class ProductRealityEvidence:
    repository: str
    candidate_sha: str
    category_results: tuple[EvidenceCategoryResult, ...]

    def validate(self) -> None:
        """Reject ambiguous evidence before it can authorize acceptance."""
        if (not isinstance(self.repository, str) or not self.repository.strip()
                or self.repository != self.repository.strip()
                or not isinstance(self.candidate_sha, str)
                or not re.fullmatch(r"[0-9a-f]{40}", self.candidate_sha)
                or self.candidate_sha == "0" * 40):
            raise ValueError("invalid Product Reality evidence identity")
        if not isinstance(self.category_results, tuple) or not self.category_results:
            raise ValueError("Product Reality requires explicit category evidence")
        names = set()
        for row in self.category_results:
            if (not isinstance(row, EvidenceCategoryResult)
                    or not isinstance(row.category, str) or not row.category.strip()
                    or row.category != row.category.strip()
                    or row.category.casefold() in names
                    or not isinstance(row.status, str)
                    or row.status not in (PASS, FAIL, HUMAN_DEBT)
                    or not isinstance(row.detail, str)):
                raise ValueError("invalid or duplicate Product Reality category")
            names.add(row.category.casefold())

    @property
    def overall_status(self) -> str:
        """FAIL if any category is FAIL. Otherwise HUMAN_DEBT if any
        category is HUMAN_DEBT -- a subjective category is never
        silently treated as passing. Otherwise PASS only when every
        category explicitly PASSed; empty or otherwise inconclusive
        evidence never defaults to PASS."""
        try:
            self.validate()
        except ValueError:
            return FAIL
        statuses = {result.status for result in self.category_results}
        if FAIL in statuses:
            return FAIL
        if HUMAN_DEBT in statuses:
            return HUMAN_DEBT
        if statuses == {PASS}:
            return PASS
        return FAIL


@runtime_checkable
class ProductRealityAdapter(Protocol):
    def evaluate(
        self, repository: str, candidate_sha: str
    ) -> ProductRealityEvidence: ...


class NotImplementedAdapter:
    def evaluate(self, repository: str, candidate_sha: str) -> ProductRealityEvidence:
        raise NotImplementedError(_NOT_IMPLEMENTED.format(repository=repository))
