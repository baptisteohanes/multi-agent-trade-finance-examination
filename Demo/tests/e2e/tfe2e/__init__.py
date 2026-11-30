"""CS22 demo end-to-end scenario runner.

Drives the 52 scenarios of ``Demo/data/dataset/scenarios`` against the DEPLOYED estate through its public APIs only (the workbench API with persona
user tokens), asserts each scenario's ``expected.runtime`` block on structured fields (never on model prose), and runs the cross-service security,
edge and cost tests of Details section 17 that a machine outside the VNet can honestly run.

Rules the code keeps:

* no password, token or document text is ever written to a file, an environment variable, a log or a result;
* persona tokens come from an interactive browser sign-in (``recorded-interactive``, the default) or, only behind an explicit flag, from the
  password flow when the tenant owner granted a Conditional Access exclusion; passwords are read from a SecureString prompt or a DPAPI file
  outside the repository and live in memory only;
* app-only tokens never sign gates, and the runner holds none;
* nothing here opens a SQL, Blob or Key Vault path from the operator machine (the private-posture test proves the opposite).
"""

__version__ = "0.1.0"
