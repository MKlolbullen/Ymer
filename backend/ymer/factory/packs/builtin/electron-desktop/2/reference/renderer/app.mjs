// The page: asks the main process through window.api and shows the answer.
const message = document.querySelector('#message');
window.api.greeting().then((text) => {
  message.textContent = text;
});
