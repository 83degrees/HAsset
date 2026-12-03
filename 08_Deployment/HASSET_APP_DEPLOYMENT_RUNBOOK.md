# Home Assistant App Custom-Repository Deployment Runbook for HAsset

**Status:** Proposed through ASTV-378. Applies after design approval to the HAsset App only. Follow the [Home Assistant App Deployment Standard](../00_Governance/01_Central/01_Standards/HOME_ASSISTANT_APP_DEPLOYMENT_STANDARD.md) and the [foundation architecture](../01_Architecture/HASSET_ARCHITECTURE.md). Home Assistant provides App-only backup and restore through its [backup interface](https://www.home-assistant.io/common-tasks/general/#backups).

## 1. Operation identity

On the governing Linear issue, record the operator, UTC observation times, operation, target environment and HAOS/Core/Supervisor versions and architecture. Record `83degrees/HAsset`, the exact source and branch, full candidate SHA, version, manifest input digest, base image digest and build link. Record App slug `hasset` plus the observed qualified Supervisor slug once available. Use `https://github.com/83degrees/HAsset#beta` on the designated initial Beta environment `ha-starburst`. Stable uses `https://github.com/83degrees/HAsset#main` on a separately selected and authorised target.

For an update, capture the prior source, Supervisor slug, known-good full SHA, version, input digest, schema version and verified backup identity. For a first install, record “no previous HAsset candidate” and use the first-install recovery procedure below.

## 2. Required authority

Record the applicable issue gate, accepted candidate and pre-deployment validation. Record explicit authority for the exact deployment and for rollback before either action. For initial publication, record separate explicit authority to make `83degrees/HAsset` permanently public after the publication preflight passes. Record the user decision, responsible operator and acknowledgement that third-party copies may persist. For Beta and stable operations, record the applicable exact-candidate deployment authority separately. Stable promotion and release follow the stable release gates. For a planned rollback drill, include App-only restoration in the operation authority. Home Assistant Core, its configuration, other Apps, devices, entities and automations are outside the operation’s scope.

## 3. Candidate deployment preflight

Complete the initial publication procedure in Section 4 before using this route for the first deployment. Repeat this candidate preflight for each install or update.

1. Confirm the target and supported CPU and platform versions. Verify the expected `#beta` or `#main` branch points to the exact accepted SHA. Confirm that the version is unique and sorts above the prior installed version for an update.
2. Validate the thin root `repository.yaml` and single App `config.yaml` at `04_Implementation/haos/source/apps/hasset/`. Check the build inputs against the candidate, run both architecture build checks, and verify that Supervisor can obtain the exact candidate and all required bases, locked dependencies and other build inputs anonymously.
3. For an update, take or verify a cold HAsset-only backup of the known-good App and its private `/data`, including the database and options. Verify the qualified App slug and version in the backup metadata. Retain the backup and access to its protected copy and recovery credentials under operator control. Record the backup reference, expected schema and initialisation marker. The normal update option also takes a pre-update App backup. Retain the known-good candidate and matching verified recovery set even if the automatic update-backup retention expires.
4. Confirm the selected source exactly matches the installed App association. Before any planned source change, establish separately how App-private data will be transferred and restored under the new Supervisor identity. Abort on a candidate mismatch, incompatible platform, missing authority, or missing rollback set for an update.

## 4. Initial publication of the repository

Keep the repository private during initial development. Run this one-time preflight when the first candidate is ready for installation.

1. Identify and record the exact repository, intended source and branch, first candidate SHA and version, intended target and purpose, review owner, publication operator and Git refs reviewed. Review the complete current tree and all reachable history across branches, tags and other refs exposed by publication. Review other material that will become public, including PRs, release assets and Actions history and logs. Check for secrets, credentials, personal data, private workbooks, registry or instance data and sensitive operational evidence. Resolve findings and verify remediation before seeking publication approval.
2. Confirm that the product licence, dependency and submodule terms, third-party assets and required notices permit publication. Verify that anonymous clone and build require no private dependency or credential. Confirm the first-install preservation and recovery disposition.
3. Record the passed preflight against the governing Linear issue. Obtain separate explicit user authority to make the repository permanently public, with acknowledgement of persistent copies. Recheck the reviewed refs and relevant exposed material at the transition and review any changes before proceeding. After the authorised transition, verify GitHub reports public visibility and an unauthenticated Git lookup resolves the intended branch to the reviewed SHA. Record the operator, UTC time and evidence. Check that repository protections relevant to the public workflow are active after the transition. If verification fails, stop and record the discrepancy.
4. Apply the separate Beta or stable deployment gates before any Supervisor action. See [GitHub’s repository visibility guidance](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility) for the effects of the transition.

## 5. Install or update

1. Under the recorded authority, add or refresh exactly the source recorded in Section 1. Verify the source, qualified slug and advertised version. Recheck the branch SHA before selecting the candidate. Install or update only that version. For an update, select the pre-update backup option.
2. Start the App and verify the installed version and running state. Compare the architecture, version and input digest from App startup logs or authenticated diagnostics with the exact candidate evidence. Verify the source branch still points to the accepted SHA. Record the running candidate evidence before continuing with the smoke checks.
3. Use Home Assistant’s App panel to enable the sidebar. Verify HAsset title/icon, all seven placeholder routes, nested refresh and their assets/links under Ingress, light/dark, keyboard access and a narrow viewport. Verify anonymous access and direct non-Supervisor access are denied, and check the manifest has no published port, Core/Supervisor API grants, shared mounts or device privileges. Record the tests without session data.
4. On first start capture schema 1 and the initialisation timestamp from protected diagnostics. Restart and verify the same marker, schema and running candidate. For the update test, use two distinct approved candidates with increasing versions, then verify the updated running identity and unchanged marker, with the expected schema. Check database integrity through the candidate’s diagnostic or approved App-only test evidence.
5. On Beta, prove the HAsset-only cold backup and restoration with the compatible prior App and its retained marker. The earlier validated candidate must exist before claiming rollback coverage. Capture the expected and actual source, version, digest, schema and marker after restore. An authorised subsequent update may be used to return to the intended Beta candidate with a fresh exact-candidate check. Never use a full Home Assistant restore to demonstrate HAsset recovery.

## 6. Ongoing public-repository hygiene

Review changes for sensitive material before pushing to public branches or posting into public PRs, releases or CI. Use synthetic fixtures, scrub examples and diagnostics, and keep credentials, private workbooks, backups, registry snapshots and sensitive deployment evidence in authorised private storage. Check new or changed dependency and third-party content licences and required notices. Keep repository protections and available secret detection active. For suspected disclosure, stop the affected publication or deployment steps, notify the owner, preserve safe evidence and follow incident handling, including revoking or rotating exposed credentials as applicable.

## 7. Failure and rollback

1. Preserve scrubbed diagnostics and any recoverable App data. Stop the failed HAsset candidate if it may continue writing to its private data. Record the failure and applicable rollback authority.
2. For a failed update, select the recorded prior App update backup or the verified matching HAsset-only backup in Home Assistant. Restore HAsset with its original Supervisor source identity using the supported App restore workflow. If that recovery would need to retrieve a build, establish access to the exact prior candidate through a separately authorised same-source recovery operation before proceeding. Abort and escalate the recovery if Supervisor cannot restore the recorded version and data together. Avoid a branch rewrite or removal/re-add as a rollback mechanism.
3. Verify source, qualified slug, previous version and input digest, running state, successful Ingress, schema and marker, database integrity and the expected repository source and access. Register any loss of changes after the backup’s recovery point. Record the failure and recovery outcome on the issue.
4. For a failed first install, stop the failed App if present, retain diagnostics and preserve any App-private data that exists. Leave the failed instance stopped pending authorised repair. There is no earlier HAsset candidate or data restore point.

## 8. Closure evidence

Record the governing issue, operator and timings, source/branch, full SHA, qualified App slug/version, target and build identity, preflight, install/update and Ingress results, persistence check results, backup/restore or rollback result, and the reference to the initial publication authority and verification. Retain only non-secret build and Home Assistant evidence. If a later operation changes the candidate or running state, verify the affected evidence again before claiming acceptance.
