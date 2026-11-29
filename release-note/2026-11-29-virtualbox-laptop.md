# Unreleased VirtualBox laptop appliance

## New features

**Offline emulator appliance.** Laptop operators can deploy an unsigned Ubuntu Minimal 24.04 image twice. The Windows deployment profile connects management to the chosen bridged adapter and gives the pair a dedicated replication network. See the VirtualBox laptop section of the deployment guide.

**Web commissioning and workspace import.** Sign in to each guest's HTTPS portal, assign the replica and collector roles, set private addresses and retention, then import the emulator workspace on VM1. Open the Schools dashboard to verify inventory and streaming telemetry.

## Known issues

The laptop profile has a fixed collector owner and a second metrics replica. Automatic Pacemaker failover and live Aruba tenant imports require the production deployment workflow. DHCP availability and wireless client isolation depend on the selected LAN. The appliance generates a self-signed browser certificate per guest.

