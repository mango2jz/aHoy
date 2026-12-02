import { Component, type ReactNode } from 'react'

interface Props {
  children: ReactNode
  /** Changing this value clears a caught error (e.g. the selected node id). */
  resetKey?: string
  /** Called before retrying, e.g. to recreate a lazy component whose import failed. */
  onRetry?: () => void
  onClose?: () => void
}

export class ErrorBoundary extends Component<Props, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true }
  }

  componentDidUpdate(prev: Props): void {
    if (this.state.failed && prev.resetKey !== this.props.resetKey) this.setState({ failed: false })
  }

  render(): ReactNode {
    if (!this.state.failed) return this.props.children
    return (
      <div role="alert" className="notice">
        <p>Couldn&apos;t load this part of the page.</p>
        <button
          type="button"
          className="btn quiet"
          onClick={() => {
            this.props.onRetry?.()
            this.setState({ failed: false })
          }}
        >
          Retry
        </button>
        {this.props.onClose ? (
          <button type="button" className="btn quiet" onClick={this.props.onClose}>
            Close
          </button>
        ) : null}
      </div>
    )
  }
}
