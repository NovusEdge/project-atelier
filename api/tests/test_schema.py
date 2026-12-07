from sqlalchemy import create_engine, text

from app import models  # noqa: F401 - registers every table on Base.metadata
from app.db import Base, schema_problems


def test_a_table_older_than_its_model_is_named_with_what_it_lacks_and_what_blocks_it(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as c:
        c.execute(
            text("CREATE TABLE projects (id VARCHAR(32) PRIMARY KEY, question TEXT NOT NULL)")
        )
    Base.metadata.create_all(engine)  # creates the other tables and leaves projects alone
    assert schema_problems(engine) == [
        "projects lacks name, archived_at, created_at, and has question, which the API never writes"
    ]
