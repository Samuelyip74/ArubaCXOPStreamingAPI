# Project documentation and release history

**Release status:** Included in version 1.0.0 build 04.

## New features

- **Project naming.** The manual and production dashboard titles use Grafana for Aruba Streaming API. Operators can continue using the existing service identifiers, Grafana UIDs and backup paths.
- **VM and cluster preparation.** Getting Started covers per-node IP configuration, persistent mounts, host tools and Pacemaker commissioning. Installation resumes at checkout and reuses the commissioned cluster.
- **Firewall and operating procedures.** The Firewall Ports chapter follows Prerequisites and lists the traffic each deployment mode requires. The manual also covers Aruba workspace commissioning, service operation and recovery.
- **Workstation access and release history.** A local Compose overlay serves the manual over loopback HTTP. After rebuilding the guide, verify production HTTPS access, compare the documented ports with the approved network policy and open the production release and dated change entries. [Runtime procedures](../Runtime.md)

## Known issues

No known issues were documented for this change.
