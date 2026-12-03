def seed_user(conn, email: str = "gamer@example.com") -> str:
    row = conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)
    ).fetchone()
    return str(row["id"])
