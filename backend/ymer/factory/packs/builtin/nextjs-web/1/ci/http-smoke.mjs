// Written by Ymer Factory. Waits for the app, then checks that the home page renders
// HTML and that /api/health says ok.
const base = process.argv[2];
const deadline = Date.now() + 60_000;

async function get(path) {
  const res = await fetch(base + path, { redirect: 'manual' });
  return { status: res.status, type: res.headers.get('content-type') || '', body: await res.text() };
}

let home;
while (!home) {
  try {
    home = await get('/');
  } catch {
    if (Date.now() > deadline) {
      console.error(`The app did not answer at ${base} within a minute.`);
      process.exit(1);
    }
    await new Promise((r) => setTimeout(r, 300));
  }
}
if (home.status !== 200 || !home.type.includes('text/html')) {
  console.error(`GET / answered ${home.status} ${home.type}:\n${home.body.slice(0, 2000)}`);
  process.exit(1);
}
console.log(`GET / answered 200 with ${home.body.length} bytes of HTML.`);
const health = await get('/api/health');
if (health.status !== 200 || !health.body.includes('ok')) {
  console.error(`GET /api/health answered ${health.status}: ${health.body.slice(0, 500)}`);
  process.exit(1);
}
console.log(`GET /api/health: ${health.body}`);
