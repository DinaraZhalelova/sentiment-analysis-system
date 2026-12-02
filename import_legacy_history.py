"""One-time manual import of the old session-based history into an account.

Run locally AFTER registering the intended account. This imports *all*
previously unowned rows from the old version, so it must only be used when
all those rows belong to the same person. Create a backup first.
"""

import sqlite3
import sys
from pathlib import Path

DB = Path(__file__).resolve().parent / "history.db"


def main():
    if not DB.exists():
        print("База history.db не найдена. Импорт не требуется.")
        return 1
    connection = sqlite3.connect(DB)
    connection.row_factory = sqlite3.Row
    try:
        cols = {row["name"] for row in connection.execute("PRAGMA table_info(analyses)")}
        if "user_id" not in cols:
            print("Сначала один раз запустите новую версию сайта: python app.py")
            return 1
        unowned = connection.execute("SELECT COUNT(*) FROM analyses WHERE user_id IS NULL").fetchone()[0]
        if not unowned:
            print("Старых записей для переноса нет.")
            return 0
        username = input("Логин аккаунта, которому принадлежат старые анализы: ").strip().lower()
        user = connection.execute("SELECT id, username FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            print("Аккаунт не найден. Сначала зарегистрируйтесь на сайте.")
            return 1
        print(f"Будет перенесено {unowned} старых записей в аккаунт {user['username']}.")
        print("ВНИМАНИЕ: это ВСЕ старые записи всех браузерных сеансов до создания аккаунтов!")
        confirm = input("Если это записи одного человека, напишите ПЕРЕНЕСТИ: ").strip()
        if confirm != "ПЕРЕНЕСТИ":
            print("Отменено. Ничего не изменено.")
            return 1
        # Make a SQLite-consistent backup before changing ownership.
        backup = DB.with_name("history_before_import.db")
        if backup.exists():
            print("Файл резервной копии history_before_import.db уже существует. Переименуйте его и повторите.")
            return 1
        with sqlite3.connect(backup) as target:
            connection.backup(target)
        with connection:
            connection.execute("UPDATE analyses SET user_id=? WHERE user_id IS NULL", (user["id"],))
        print(f"Готово. Перенесено {unowned} записей. Резервная копия: {backup.name}")
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    sys.exit(main())
