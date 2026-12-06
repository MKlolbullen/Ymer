import { db } from '@/lib/db';
import { listItems } from '@/lib/items';
import AddItem from './add-item';

export const dynamic = 'force-dynamic';

export default function Home() {
  const items = listItems(db());
  return (
    <>
      <div className="page-header">
        <h1>Items</h1>
      </div>
      <AddItem />
      {items.length === 0 ? (
        <div className="empty-state">
          <h2>No items yet</h2>
          <p>Add the first one with the form above.</p>
        </div>
      ) : (
        <ul className="list">
          {items.map((item) => (
            <li key={item.id}>{item.name}</li>
          ))}
        </ul>
      )}
    </>
  );
}
