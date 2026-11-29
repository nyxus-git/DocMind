import React from 'react';
import Link from 'next/link';
import { Logo } from '../ui/Logo';
import { Icon } from '../ui/Icon';
import { ThemeToggle } from '../ui/ThemeToggle';

const POINTS = [
  'Every answer cited to the page and passage',
  'Workspaces with roles for your whole team',
  'Your documents are never used to train models',
];

export function AuthShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="grid min-h-screen lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
      {/* Brand panel */}
      <aside className="brand-gradient relative hidden flex-col justify-between overflow-hidden p-10 text-white lg:sticky lg:top-0 lg:flex lg:h-screen xl:p-12">
        <div className="bg-dots pointer-events-none absolute inset-0 opacity-30 [--fg:#fff]" aria-hidden="true" />
        <div className="pointer-events-none absolute -right-24 -top-24 size-96 rounded-full bg-white/10 blur-3xl" aria-hidden="true" />
        <Link href="/" className="relative inline-flex w-fit" aria-label="DocMind home">
          <Logo light />
        </Link>

        <div className="relative">
          <p className="max-w-md text-[2.1rem] font-semibold leading-[1.08] tracking-[-0.035em] xl:text-[2.3rem]">
            Every answer comes with the page to prove it.
          </p>
          <ul className="mt-5 space-y-2.5 text-[15px] text-white/85">
            {POINTS.map(p => (
              <li key={p} className="flex items-start gap-2.5">
                <span className="mt-0.5 inline-flex size-5 shrink-0 items-center justify-center rounded-full bg-white/15">
                  <Icon name="check" className="size-3.5" strokeWidth={2.6} />
                </span>
                {p}
              </li>
            ))}
          </ul>
          <figure className="mt-7 max-w-md rounded-xl bg-paper p-5 text-paper-fg shadow-pop ring-1 ring-white/20 xl:p-6">
            <figcaption className="mb-2.5 flex justify-between text-[11px] text-paper-fg/55">
              <span>Master_Services_Agreement.pdf</span>
              <span>Page 14</span>
            </figcaption>
            <blockquote className="font-serif text-[14px] leading-[1.7] xl:text-[15px]">
              <span className="text-paper-fg/55">11.2 </span>
              <span className="mark-strong">
                Supplier&rsquo;s total aggregate liability shall not exceed the fees paid in the twelve (12) months
                preceding the claim.
              </span>
            </blockquote>
          </figure>
        </div>

        <p className="relative text-sm text-white/60">Sample contract text, shown for illustration.</p>
      </aside>

      {/* Form side */}
      <div className="flex min-h-screen flex-col bg-bg">
        <div className="flex items-center justify-between px-5 py-3 sm:px-8">
          <Link href="/" className="lg:invisible" aria-label="DocMind home">
            <Logo />
          </Link>
          <ThemeToggle />
        </div>
        <main className="flex flex-1 items-center justify-center px-4 pb-6 pt-1 sm:px-8">
          <div className="w-full max-w-[28rem] rounded-2xl border border-line bg-surface p-6 shadow-card sm:p-7">{children}</div>
        </main>
      </div>
    </div>
  );
}
