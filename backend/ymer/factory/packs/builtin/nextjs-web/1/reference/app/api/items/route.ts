import { db } from '@/lib/db';
import { addItem, listItems } from '@/lib/items';

export const dynamic = 'force-dynamic';

export function GET() {
  return Response.json(listItems(db()));
}

export async function POST(request: Request) {
  const body = await request.json().catch(() => null);
  const result = addItem(db(), body?.name);
  if ('error' in result) return Response.json(result, { status: 422 });
  return Response.json(result, { status: 201 });
}
