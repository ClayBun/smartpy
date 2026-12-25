"""CPython-only fixture: sqlite3 is outside the verified Monty stdlib subset."""

import sqlite3

connection = sqlite3.connect(":memory:")
row = connection.execute("select 40 + 2").fetchone()
print("sqlite-fixture", row[0])
