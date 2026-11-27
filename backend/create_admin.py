import sqlite3
from werkzeug.security import generate_password_hash

conn = sqlite3.connect('screensense.db')
conn.execute(
    "INSERT OR IGNORE INTO users (name, email, password, role, is_active) VALUES (?, ?, ?, ?, ?)",
    ('Admin', 'admin@screensense.com', generate_password_hash('Admin@123!'), 'admin', 1)
)
conn.commit()
conn.close()
print('Admin user created!  Email: admin@screensense.com   Password: Admin@123!')
