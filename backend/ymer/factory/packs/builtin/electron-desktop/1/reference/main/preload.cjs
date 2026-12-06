// The only bridge between the page and the main process: a small, named API.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('api', {
  greeting: () => ipcRenderer.invoke('app:greeting'),
});
