"""Keep the standalone legacy schema script out of pytest collection.

The frozen test_schema.py is executed as a script by test_schema_contract.py;
it is not a pytest test module and expects schema.sql beside it.
"""

collect_ignore = ["test_schema.py"]
