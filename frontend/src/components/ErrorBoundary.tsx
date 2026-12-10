import React from 'react';

interface Props {
  name: string;
  resetKey?: string;
  children: React.ReactNode;
}

interface State {
  hasError: boolean;
  message: string;
}

export class ErrorBoundary extends React.Component<Props, State> {
  state: State = { hasError: false, message: '' };

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, message: error.message || '渲染异常' };
  }

  componentDidUpdate(prevProps: Props) {
    if (this.state.hasError && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ hasError: false, message: '' });
    }
  }

  componentDidCatch(error: Error) {
    console.error(`[ErrorBoundary:${this.props.name}]`, error);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center"
          style={{ background: 'var(--bg-canvas)', color: 'var(--ink-secondary)' }}
        >
          <p className="text-[14px] font-medium" style={{ color: 'var(--ink-primary)' }}>
            {this.props.name} 异常
          </p>
          <p className="max-w-sm text-[12px]" style={{ color: 'var(--ink-muted)' }}>
            {this.state.message}
          </p>
          <button
            onClick={() => this.setState({ hasError: false, message: '' })}
            className="tactile btn-surface h-9 rounded-[11px] px-4 text-[13px] font-medium"
          >
            恢复
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
