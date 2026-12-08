"""
Reach sbx from a runner that does not run it.

Only the server's user runs ``sbx`` on a host with a runner per
project: a runner gets no ``kvm`` and no control of sbx's policy. A
small service running as the server's user does a runner's sbx work
over a local socket. It knows each caller by the socket's peer
credentials, and answers only the users its root-owned config names.
A runner on a single-user host still runs sbx itself.
"""
