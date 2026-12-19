// The app's page timer slows down when minimized. Wait for each frame to be
// consumed before scheduling another so a blocked page never queues up ticks.
self.onmessage = ({data:delay}) => setTimeout(() => self.postMessage(null), delay);
