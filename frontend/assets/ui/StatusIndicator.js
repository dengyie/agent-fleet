/** Local awesome-ui adaptation; original Vanilla contract inspected at revision 864ffa0. */
const Base = typeof HTMLElement === 'undefined' ? class {} : HTMLElement;
const STATUS = new Set(['online', 'offline', 'busy', 'connecting', 'error']);

export class StatusIndicatorElement extends Base {
  static get observedAttributes() { return ['status', 'label', 'show-dot']; }
  connectedCallback() { this.render(); }
  attributeChangedCallback() { this.render(); }
  render() {
    if (typeof document === 'undefined') return;
    const status = STATUS.has(this.getAttribute('status')) ? this.getAttribute('status') : 'offline';
    const label = this.getAttribute('label') || '未知';
    const state = status === 'online' ? 'online' : status === 'busy' || status === 'connecting' ? 'busy' : 'offline';
    const pill = document.createElement('span');
    pill.className = 'engine-health-status-pill engine-health-status-' + state;
    if (this.getAttribute('show-dot') !== 'false') {
      const dot = document.createElement('span'); dot.className = 'engine-health-status-dot'; dot.setAttribute('aria-hidden', 'true'); pill.append(dot);
    }
    const text = document.createElement('span'); text.textContent = label; pill.append(text);
    this.replaceChildren(pill);
    this.setAttribute('role', 'status');
  }
}

if (typeof customElements !== 'undefined' && !customElements.get('status-indicator')) {
  customElements.define('status-indicator', StatusIndicatorElement);
}
