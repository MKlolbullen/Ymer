import { describe, expect, test } from 'vitest';
import { openDb } from '../lib/db';
import { addItem, listItems } from '../lib/items';

describe('items', () => {
  test('added items are listed in order', () => {
    const db = openDb(':memory:');
    addItem(db, ' First ');
    addItem(db, 'Second');
    expect(listItems(db).map((i) => i.name)).toEqual(['First', 'Second']);
  });

  test('an item needs a name', () => {
    expect(addItem(openDb(':memory:'), '  ')).toEqual({ error: 'A name is required.' });
  });
});
