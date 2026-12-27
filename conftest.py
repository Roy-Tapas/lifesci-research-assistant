"""Root pytest configuration: loads the fixtures of the test folders whose conftest.py would clash.

Two ``conftest.py`` files outside packages both import as the module ``conftest``, which stops a
single ``pytest`` run over the whole repo. Their fixtures live in uniquely named modules instead.
"""

pytest_plugins = ["ingestion_fixtures", "deploy_fixtures"]
