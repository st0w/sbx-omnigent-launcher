"""
The host-wide memory budget every microVM is admitted against.

The server and every pipeline runner create VMs on one host. Each used
to cap itself as if it had the host alone, so two campaigns together
could ask for more memory than the host has. Every VM is now charged
its own memory against one budget: the host's memory less a reserve.
A VM waits for room instead of failing.
"""
