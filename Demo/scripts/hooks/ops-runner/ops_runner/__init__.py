"""ops-runner: the in-VNet data-plane job of the CS22 demo (P10-T05).

The operator machine cannot reach the private SQL, Blob and Key Vault data planes, so schema, SQL users, seed, reset, directory sync, the warm-up ping and the pack upload run
here, in the Container Apps Job `ops-runner`, as the user-assigned identity that is the SQL Entra administrator. Contract: Demo/docs/architecture/interfaces.md section 20.

Entry: ``python -m ops_runner --mode <m1,m2,...> --args-b64 <base64 JSON> --run-id <guid>``. Output is one JSON object per line on stdout: ``{"ops":"step",...}`` per mode and a final
``{"ops":"result",...}``. Lines carry counts, names and statuses only, never tokens, connection strings, SQL rows of case data or document text.
"""

__version__ = "0.1.0"
