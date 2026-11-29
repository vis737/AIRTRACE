// WebSocket client with exponential backoff and an explicit connection status.
export class LiveSocket {
  constructor({ onSnapshot, onStatus, onError }) {
    this.onSnapshot = onSnapshot;
    this.onStatus = onStatus;
    this.onError = onError;
    this.backoff = 1000;
    this.timer = null;
    this.status = "connecting";
    this.lastMessageAt = 0;
    this.socket = null;
  }

  url() {
    const scheme = window.location.protocol === "https:" ? "wss" : "ws";
    return `${scheme}://${window.location.host}/ws`;
  }

  connect() {
    clearTimeout(this.timer);
    this.setStatus("connecting");
    let socket;
    try {
      socket = new WebSocket(this.url());
    } catch (error) {
      this.onError?.(error);
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;

    socket.onopen = () => {
      this.backoff = 1000;
      this.setStatus("open");
    };

    socket.onmessage = (event) => {
      this.lastMessageAt = Date.now();
      try {
        this.onSnapshot(JSON.parse(event.data));
      } catch (error) {
        this.onError?.(error);
      }
    };

    socket.onclose = () => {
      this.setStatus("closed");
      this.scheduleReconnect();
    };

    socket.onerror = () => {
      // onclose follows; closing here just makes the failure immediate.
      socket.close();
    };
  }

  setStatus(status) {
    this.status = status;
    this.onStatus?.(status);
  }

  scheduleReconnect() {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.backoff = Math.min(this.backoff * 1.7, 10000);
      this.connect();
    }, this.backoff);
  }
}
