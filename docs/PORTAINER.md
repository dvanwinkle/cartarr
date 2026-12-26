# Portainer on Docker Standalone

Use a single replica on one Docker host with persistent local SQLite storage. This stack uses loopback port binding and is intended for Docker Standalone. Do not scale it or share its database over a network filesystem.

## Preview

1. Check the [publishing run](https://github.com/dvanwinkle/cartarr/actions) and [package](https://github.com/users/dvanwinkle/packages/container/package/cartarr). If the package is private, configure Portainer's GHCR registry with a read-only package credential or build locally from the repository.
2. Create two empty, separate host directories for preview. Avoid mounting production folders during evaluation.
3. In Portainer select **Stacks → Add stack → Web editor**, name the stack cartarr and paste [portainer.yaml](../portainer.yaml). Set UI_PASSWORD (unique, 12+ characters), DOWNLOAD_PATH and INBOX_PATH (existing absolute host paths), ENABLE_LIVE=false and CARTARR_TAG=sha-<full commit hash> from a successful build. The default main tag moves. Restrict stack and volume access to administrators.
4. Deploy the stack. Check the container health, then use an SSH tunnel to port 7879. Sign in as admin. Configure connections as described in the [README](../README.md). Attach a shared external Docker network if service names need Docker DNS. The default stack creates a persistent stack-scoped state volume.
5. Confirm that only expected wants appear. Compare systems, hashes and search results against an authorized test release. Verify a blocked candidate stays blocked. Check that no transfers appear in RDTClient.

## After explicit download authorization

- Stop the stack and back up the state volume. Map DOWNLOAD_PATH read-only to the dedicated completed tree. UID 10001 must be able to traverse directories and read files. For an RDT content_path of /data/downloads/cartarr/Moon.gb and remote root /data/downloads, the file must appear at /downloads/cartarr/Moon.gb. Keep the tree stable and separate from the inbox.
- For folder delivery mount the watched inbox at INBOX_PATH with write access for UID 10001. Verify hard links work, the watcher ignores hidden .part files and the resulting files are readable. For upload keep an empty scratch inbox mount and use a read-and-manage token. Check proxy body limits and inbox writability.
- Review all approvals. Set ENABLE_LIVE=true and recreate the stack. A previously saved live mode can resume immediately. For a new setup enter RDTClient credentials, choose folder or upload, test and save. Start with a single authorized fixture. Check the cartarr category, restart during tracking and verify one submission, one verified file and a later arrived or sent state.
- Pause stops future processing for a want. It cannot cancel a transfer already sent to RDTClient. Recheck runs a full sync and can process other approved jobs. A missing provider row or uncertain delivery never triggers blind resubmission. Inspect provider hash and category, inbox and library before intervening. Resolve held items in RetroHarbor. For an ambiguous submission restore the matching job in RDTClient only after confirming absence. An interrupted delivery may need manual completion in RetroHarbor. There is no forced receipt reset.

## Upgrade and rollback

Stop the stack, note the current image digest and volume name, then take a protected offline backup of /config. Change CARTARR_TAG to the desired immutable build, set ENABLE_LIVE=false, redeploy with the same volume and verify History and Queue. To roll back, stop the worker and preserve the latest database. Pin the prior image and start in preview. If an older schema requires a backup, reconcile every transfer since that backup before re-enabling live actions. Never delete the state volume to retry a job. Leave library files and other clients' downloads intact.

## Isolated Docker Swarm preview

For a Swarm environment use [portainer.swarm.yaml](../portainer.swarm.yaml) instead of the Standalone stack. This file pins the tested multi-platform image by digest and disables live actions. It has no host ports, production mounts or service credentials.

1. Create a Swarm secret named `cartarr_ui_password` with a unique password of at least 12 characters. Only the Cartarr task receives the secret.
2. Create a stack named `cartarr` using the Swarm file. Set CARTARR_NODE to the exact hostname of an active node. Keep it fixed because the state volume is local to that node.
3. Verify one running task, a healthy container and the expected image digest. From the task console use `python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:7879/health').status)"` to check for HTTP 200.
4. Browser access requires a trusted internal proxy or tunnel to container port 7879. Keep the dashboard private. No proxy route is created by this file.
5. To stop the preview, scale the service to zero and preserve its volume and secret. Before updating the image, record the prior digest and back up the stopped database. Restore the prior digest on the same node for rollback.
