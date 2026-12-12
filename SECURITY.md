# Security

Report suspected vulnerabilities through the repository's private vulnerability
reporting feature. Include the version, Windows version, and a minimal description.
Use example addresses and credentials in reports.

The workbench is for a trusted Windows desktop and binds to loopback. It can
launch local programs and manage Xray with the permissions of the Windows user
running it. Keep the management port on the local machine. Protect local
configuration, backups, Agent profiles and intercepted URL logs using Windows
file permissions. Agent profiles separate login configuration by directory.
They share the permissions of the same Windows user.
