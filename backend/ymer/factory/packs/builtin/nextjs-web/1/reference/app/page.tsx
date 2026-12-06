import { db } from '@/lib/db';
import { listItems } from '@/lib/items';
import AddItem from './add-item';

export const dynamic = 'force-dynamic';

export default function Home() {
  const items = listItems(db());
  return (
    <main>
      <h1>{{app}}</h1>
      <AddItem />
      {items.length === 0 ? (
        <p>Nothing here yet.</p>
      ) : (
        <ul>
          {items.map((item) => (
            <li key={item.id}>{item.name}</li>
          ))}
        </ul>
      )}
    </main>
  );
}
