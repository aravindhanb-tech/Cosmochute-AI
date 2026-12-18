// Fail-closed: nothing is allowed unless a permit below matches, and any forbid wins.

@id("cosmo.read.signed-in-user")
permit (principal, action == Cosmo::Action::"READ", resource)
when { principal.signed_in && principal.tiers.contains("READ") && resource.tier == "READ" };

@id("cosmo.draft.own-request")
permit (principal, action == Cosmo::Action::"DRAFT", resource)
when { principal.signed_in && principal.tiers.contains("DRAFT") && resource.tier == "DRAFT"
       && context.provenance == "user_intent" };

// a WRITE is only ever staged here; it runs after Inspect Diff -> Approve & Commit by the same person
@id("cosmo.write.own-request-staged")
permit (principal, action == Cosmo::Action::"WRITE", resource)
when { principal.signed_in && principal.tiers.contains("WRITE") && resource.tier == "WRITE"
       && context.provenance == "user_intent" };

// an event-driven workflow (CI failure, spec change, Teams message action) may STAGE an allow-listed change for the
// person it runs for; it never commits: Inspect Diff -> Approve & Commit by that person is still required
@id("cosmo.write.workflow-staged")
permit (principal, action == Cosmo::Action::"WRITE", resource)
when { principal.signed_in && principal.tiers.contains("WRITE") && resource.tier == "WRITE"
       && resource.workflow_stage && context.provenance == "workflow" };

@id("cosmo.forbid.cross-user")
forbid (principal, action, resource)
when { context.caller != context.on_behalf_of };

@id("cosmo.forbid.missing-credential")
forbid (principal, action, resource)
unless { context.has_credential };

@id("cosmo.forbid.no-relationship")
forbid (principal, action, resource)
unless { context.relationship };

@id("cosmo.forbid.level-mismatch")
forbid (principal, action, resource)
when { (action == Cosmo::Action::"READ" && resource.tier != "READ")
    || (action == Cosmo::Action::"DRAFT" && resource.tier != "DRAFT")
    || (action == Cosmo::Action::"WRITE" && resource.tier != "WRITE") };
