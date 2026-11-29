# Project documentation and release history

**Release status:** Included in version 1.0.0 build 04.

## Operator-facing changes

- The administrator manual and production dashboard titles use **Grafana for Aruba Streaming API**. Service identifiers, Grafana UIDs and backup paths retain their existing values.
- The manual covers VM preparation, Pacemaker and manual installation, Aruba workspace commissioning, service operation and recovery. The **Firewall Ports** chapter follows **Prerequisites** and lists the permitted traffic for each deployment mode.
- Workstations can serve the manual over loopback HTTP using the local Compose overlay. Production nodes serve the manual over HTTPS.

- Getting Started now includes per-node IP configuration, persistent mount preparation, host tools and pre-checkout Pacemaker commissioning. Installation resumes at repository checkout and reuses the commissioned cluster.

## Upgrade verification

Rebuild the guide after updating the checkout. Open **Prerequisites**, proceed to **Firewall Ports**, and compare the published ports with the approved network policy. Confirm that the release and dated change entries are accessible. [Runtime procedures](../Runtime.md)
