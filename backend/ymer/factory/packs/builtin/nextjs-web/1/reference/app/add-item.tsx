'use client';

import { useRouter } from 'next/navigation';
import { useState } from 'react';

export default function AddItem() {
  const router = useRouter();
  const [name, setName] = useState('');
  const [error, setError] = useState('');

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    const res = await fetch('/api/items', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    if (!res.ok) {
      setError((await res.json()).error ?? 'Could not add it.');
      return;
    }
    setName('');
    setError('');
    router.refresh();
  }

  return (
    <form onSubmit={submit}>
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="New item" aria-label="New item" />
      <button type="submit">Add</button>
      {error && <p className="error">{error}</p>}
    </form>
  );
}
