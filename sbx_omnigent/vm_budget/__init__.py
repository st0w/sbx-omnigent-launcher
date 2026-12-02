"""
The host-wide memory budget every microVM is admitted against.

The server and every pipeline runner create VMs on one host. Each used
to cap itself as if it had the host alone, so two campaigns together
could ask for more memory than the host has. Every VM is now charged
its own memory against one budget: the host's memory less a reserve.
A VM waits for room instead of failing.

Disk is shared the same way, per run rather than per VM: each run sets
aside the disk it expects to need, and a run that starts later counts
it as taken (see :mod:`sbx_omnigent.vm_budget.disk`).
"""
