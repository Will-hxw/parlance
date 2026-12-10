import React, { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';

export interface SelectOption<T extends string | number = string> {
  value: T;
  label: string;
}

interface SelectPickerProps<T extends string | number = string> {
  options: SelectOption<T>[];
  value: T;
  onChange: (value: T) => void;
  placeholder?: string;
  disabled?: boolean;
  align?: 'left' | 'right';
  size?: 'sm' | 'md';
  surface?: 'surface' | 'canvas';
  className?: string;
  menuClassName?: string;
}

/**
 * Custom borderless dropdown replicating Will-hxw/cqu-rudang ChoicePicker.
 * Completely replaces native OS <select> menus for crisp editorial consistency.
 */
export function SelectPicker<T extends string | number = string>({
  options,
  value,
  onChange,
  placeholder = '选择',
  disabled = false,
  align = 'left',
  size = 'md',
  surface = 'surface',
  className = '',
  menuClassName = '',
}: SelectPickerProps<T>) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open) return;
    const onOutside = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onOutside);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('mousedown', onOutside);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [open]);

  const activeOpt = options.find((o) => o.value === value);
  const triggerHeight = size === 'sm' ? 'h-8 rounded-[10px] px-2.5 text-[12px]' : 'h-9.5 rounded-[12px] px-3 text-[12.5px]';
  const bgVar = surface === 'canvas' ? 'var(--bg-canvas)' : 'var(--surface)';

  return (
    <div ref={rootRef} className={`relative inline-block ${className}`}>
      <button
        type="button"
        disabled={disabled}
        onClick={() => !disabled && setOpen((v) => !v)}
        className={`tactile inline-flex w-full items-center justify-between gap-2 font-medium disabled:opacity-45 ${triggerHeight}`}
        style={{ background: bgVar, color: 'var(--ink-primary)' }}
      >
        <span className="min-w-0 truncate">{activeOpt ? activeOpt.label : placeholder}</span>
        <ChevronDown
          size={13}
          className={`shrink-0 transition-transform duration-200 ${open ? 'rotate-180' : ''}`}
          style={{ color: 'var(--ink-muted)' }}
        />
      </button>

      {open && (
        <div
          className={`animate-popover shadow-desktop no-scrollbar absolute top-full z-50 mt-1.5 flex max-h-64 min-w-full flex-col gap-0.5 overflow-y-auto rounded-[16px] p-1.5 ${
            align === 'right' ? 'right-0' : 'left-0'
          } ${menuClassName}`}
          style={{ background: 'var(--bg-canvas)' }}
        >
          {options.length === 0 ? (
            <div className="px-3 py-2 text-[12px]" style={{ color: 'var(--ink-muted)' }}>
              暂无选项
            </div>
          ) : (
            options.map((opt) => {
              const active = opt.value === value;
              return (
                <button
                  key={String(opt.value)}
                  type="button"
                  onClick={() => {
                    onChange(opt.value);
                    setOpen(false);
                  }}
                  className="tactile flex w-full items-center justify-between gap-3 rounded-[10px] px-3 py-2 text-left text-[12.5px]"
                  style={{
                    background: active ? 'var(--selected-fill)' : 'transparent',
                    color: active ? 'var(--selected-ink)' : 'var(--ink-primary)',
                    fontWeight: active ? 600 : 400,
                  }}
                  onMouseEnter={(e) => {
                    if (!active) e.currentTarget.style.background = 'var(--surface)';
                  }}
                  onMouseLeave={(e) => {
                    if (!active) e.currentTarget.style.background = 'transparent';
                  }}
                >
                  <span className="truncate">{opt.label}</span>
                  {active && <Check size={13} className="shrink-0" />}
                </button>
              );
            })
          )}
        </div>
      )}
    </div>
  );
}
