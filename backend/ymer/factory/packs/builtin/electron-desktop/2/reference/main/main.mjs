// The main process: opens the window and answers the renderer through preload.cjs.
import { app, BrowserWindow, ipcMain } from 'electron';
import { fileURLToPath } from 'node:url';

import { greeting } from '../src/greeting.mjs';

const here = (path) => fileURLToPath(new URL(path, import.meta.url));

function createWindow() {
  const win = new BrowserWindow({
    width: 960,
    height: 680,
    title: '{{app}}',
    webPreferences: {
      preload: here('./preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  win.loadFile(here('../renderer/index.html'));
}

ipcMain.handle('app:greeting', () => greeting(app.getName()));

app.whenReady().then(() => {
  createWindow();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
