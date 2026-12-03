# Home Assistant App Custom-Repository Deployment Runbook for HAsset

**Status:** Proposed through ASTV-378. Applies after design approval to the HAsset App only. Follow the [Home Assistant App Deployment Standard](../00_Governance/01_Central/01_Standards/HOME_ASSISTANT_APP_DEPLOYMENT_STANDARD.md) and the [foundation architecture](../01_Architecture/HASSET_ARCHITECTURE.md). Home Assistant provides App-only backup and restore through its [backup interface](https://www.home-assistant.io/common-tasks/general/#backups).

## 1. Operation identity

On the governing Linear issue, record the operator, UTC observation times, operation, target environment and HAOS/Core/Supervisor versions and architecture. Record `83degrees/HAsset`, the exact source and branch, full candidate SHA, version, manifest input digest, base image digest and build link. Record App slug `hasset` plus the observed qualified Supervisor slug once available. Use `https://github.com/83degrees/HAsset#beta` on the designated initial Beta environment `ha-starburst`. Stable uses `https://github.com/83degrees/HAsset#main` on a separately selected and authorised target.

For an update, capture the prior source, Supervisor slug, known-good full SHA, version, input digest, schema version and verified backup identity. For a first install, record “no previous HAsset candidate” and use the first-install recovery procedure below.

## 2. Required authority

Record the applicable issue gate, accepted candidate and pre-deployment validation. Record explicit authority for the exact deployment and for rollback before either action. Record separate, bounded authority before changing repository visibility, including the operator, purpose, target, start/end conditions and acknowledgement that third-party copies may persist. For a planned rollback drill, include App-only restoration in the operation authority. Home Assistant Core, its configuration, other Apps, devices, entities and automations are outside the operation’s scope.

## 3. Repository and publication preflight

1. Confirm the target and supported CPU and platform versions. Verify the expected `#beta` or `#main` branch points to the exact accepted SHA. Confirm that the version is unique and sorts above the prior installed version for an update.
2. Validate the thin root `repository.yaml` and single App `config.yaml` at `04_Implementation/haos/source/apps/hasset/`. Check the build inputs against the candidate, run both architecture build checks, and verify that all bases, locked dependencies and required content are anonymously obtainable during the operation.
3. Before seeking or using a public window, review the full tree and reachable history for secrets, personal data, private workbooks, registry data and other sensitive content. Verify dependency/submodule access and licensing, and record the review.
4. For an update, take or verify a cold HAsset-only backup of the known-good App and its private `/data`, including the database and options. Verify the qualified App slug and version in the backup metadata. Retain the backup and access to its protected copy and recovery credentials under operator control. Record the backup reference, expected schema and initialisation marker. The normal update option also takes a pre-update App backup. Retain the known-good candidate and matching verified recovery set even if the automatic update-backup retention expires.
5. Confirm the selected source exactly matches the installed App association. Before any planned source change, establish separately how App-private data will be transferred and restored under the new Supervisor identity. Abort on a candidate mismatch, incompatible platform, missing authority, or missing rollback set for an update.

## 4. Public-window boundary

If the authorised operation requires anonymous Git access, open only the recorded repository and record verification and time. Begin after preflight and close immediately after candidate identity is verified, or at the authorised deadline, whichever comes first. Stop on an unexpected branch movement or any unverified identity. The responsible operator restores private visibility and records independent verification.

## 5. Install or update

1. Under the recorded authority, add or refresh exactly the source recorded in Section 1. Verify the source, qualified slug and advertised version. Recheck the branch SHA before selecting the candidate. Install or update only that version. For an update, select the pre-update backup option.
2. Start the App and verify the installed version and running state. Compare the architecture, version and input digest from App startup logs or authenticated diagnostics with the exact candidate evidence. Verify the source branch still points to the accepted SHA. Close the public window as in Section 6 before longer smoke checks.
3. Use Home Assistant’s App panel to enable the sidebar. Verify HAsset title/icon, all seven placeholder routes, nested refresh and their assets/links under Ingress, light/dark, keyboard access and a narrow viewport. Verify anonymous access and direct non-Supervisor access are denied, and check the manifest has no published port, Core/Supervisor API grants, shared mounts or device privileges. Record the tests without session data.
4. On first start capture schema 1 and the initialisation timestamp from protected diagnostics. Restart and verify the same marker, schema and running candidate. For the update test, use two distinct approved candidates with increasing versions, then verify the updated running identity and unchanged marker, with the expected schema. Check database integrity through the candidate’s diagnostic or approved App-only test evidence.
5. On Beta, prove the HAsset-only cold backup and restoration with the compatible prior App and its retained marker. The earlier validated candidate must exist before claiming rollback coverage. Capture the expected and actual source, version, digest, schema and marker after restore. An authorised subsequent update may be used to return to the intended Beta candidate with a fresh exact-candidate check. Never use a full Home Assistant restore to demonstrate HAsset recovery.

## 6. Close the public window

Restore private visibility at once after the bounded operation or on failure. Verify the private state through an authenticated repository view and verify anonymous access no longer works. Record both checks and times against the governing issue. If privacy restoration cannot be verified, stop and notify the user promptly. Treat the repository as public pending verification and follow the applicable incident procedure for suspected disclosure.

## 7. Failure and rollback

1. Restore privacy first if a window is open. Preserve scrubbed diagnostics and any recoverable App data. Stop the failed HAsset candidate if it may continue writing to its private data. Record the failure and applicable rollback authority.
2. For a failed update, select the recorded prior App update backup or the verified matching HAsset-only backup in Home Assistant. Restore HAsset with its original Supervisor source identity using the supported App restore workflow. If that recovery would need to retrieve a build, establish access to the exact prior candidate through a separately authorised same-source recovery operation before proceeding. Abort and escalate the recovery if Supervisor cannot restore the recorded version and data together. Avoid a branch rewrite or removal/re-add as a rollback mechanism.
3. Verify source, qualified slug, previous version and input digest, running state, successful Ingress, schema and marker, database integrity and repository privacy. Register any loss of changes after the backup’s recovery point. Record the failure and recovery outcome on the issue.
4. For a failed first install, stop the failed App if present, retain diagnostics and preserve any App-private data that exists. Restore privacy and leave the failed instance stopped pending authorised repair. There is no earlier HAsset candidate or data restore point.

## 8. Closure evidence

Record the governing issue, operator and timings, source/branch, full SHA, qualified App slug/version, target and build identity, preflight, install/update and Ingress results, persistence check results, backup/restore or rollback result, and any publication authority and verified visibility transition. Retain only non-secret build and Home Assistant evidence. If a later operation changes the candidate or running state, verify the affected evidence again before claiming acceptance.
