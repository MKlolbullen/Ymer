'use client';

import { useRouter } from 'next/navigation';
import { useState } from 'react';

export default function AddItem() {
  const router = useRouter();
  const [name, setName] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true);
    const res = await fetch('/api/items', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    setSaving(false);
    if (!res.ok) {
      setError((await res.json()).error ?? 'Could not add it. Try again.');
      return;
    }
    setName('');
    setError('');
    router.refresh();
  }

  return (
    <form className="form-row add-form" onSubmit={submit}>
      <div className="field">
        <label htmlFor="new-item">New item</label>
        <input
          id="new-item"
          value={name}
          onChange={(e) => setName(e.target.value)}
          aria-invalid={error ? 'true' : undefined}
          aria-describedby={error ? 'new-item-error' : undefined}
        />
        {error && (
          <p id="new-item-error" className="field-error">
            {error}
          </p>
        )}
      </div>
      <button type="submit" disabled={saving}>
        {saving ? 'Adding…' : 'Add item'}
      </button>
    </form>
  );
}
