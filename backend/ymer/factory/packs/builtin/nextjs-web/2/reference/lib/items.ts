import type { Db } from './db';

/** One record of the app. Replace it with the app's own records. */
export type Item = { id: number; name: string };

export function listItems(db: Db): Item[] {
  return db.prepare('SELECT id, name FROM items ORDER BY id').all() as Item[];
}

/** Adds an item, or returns an error message for the person to read. */
export function addItem(db: Db, rawName: unknown): Item | { error: string } {
  const name = typeof rawName === 'string' ? rawName.trim() : '';
  if (!name) return { error: 'A name is required.' };
  if (name.length > 200) return { error: 'The name is too long.' };
  const info = db.prepare('INSERT INTO items (name) VALUES (?)').run(name);
  return { id: Number(info.lastInsertRowid), name };
}
