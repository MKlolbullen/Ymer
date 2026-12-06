import fs from 'node:fs';
import path from 'node:path';
import Database from 'better-sqlite3';

export type Db = Database.Database;

/** Opens the database and creates the tables. ':memory:' gives a fresh one for tests. */
export function openDb(file = process.env.DATABASE_PATH ?? 'data/app.db'): Db {
  if (file !== ':memory:') fs.mkdirSync(path.dirname(path.resolve(file)), { recursive: true });
  const db = new Database(file);
  db.pragma('journal_mode = WAL');
  db.exec('CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL)');
  return db;
}

let shared: Db | undefined;

/** The app's one connection, opened on first use. */
export function db(): Db {
  shared ??= openDb();
  return shared;
}
