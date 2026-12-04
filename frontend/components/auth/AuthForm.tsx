'use client';

import React, { useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { ApiClient, CompanyDomainLookupDTO } from '../../lib/api';
import { establishSession, friendlyError, slugify } from '../../lib/auth-flow';
import { loadSession, portalHomeForSession, saveSession } from '../../lib/session';
import { Button, inputClass, Spinner } from '../ui/Button';
import { Icon } from '../ui/Icon';

type Mode = 'signin' | 'signup' | 'forgot';
type FieldName = 'fullName' | 'companyName' | 'slug' | 'email' | 'password' | 'confirmPassword' | 'otp';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const SLUG_RE = /^[a-z0-9](?:[a-z0-9-]{0,60}[a-z0-9])?$/;

function Field({
  label,
  hint,
  error,
  children,
  action,
  htmlFor,
}: {
  label: string;
  hint?: string;
  error?: string;
  children: React.ReactNode;
  action?: React.ReactNode;
  htmlFor: string;
}) {
  return (
    <div>
      <div className="mb-1 flex items-center justify-between">
        <label htmlFor={htmlFor} className="text-xs font-semibold text-fg">
          {label}
        </label>
        {action}
      </div>
      {children}
      {error ? (
        <p className="mt-1 text-xs text-danger">{error}</p>
      ) : (
        hint && <p className="mt-1 text-[12px] text-faint">{hint}</p>
      )}
    </div>
  );
}

function PasswordStrength({ password }: { password: string }) {
  if (!password) return null;
  let score = 0;
  if (password.length >= 8) score += 1;
  if (/[A-Z]/.test(password) && /[a-z]/.test(password)) score += 1;
  if (/[0-9]/.test(password) || /[^A-Za-z0-9]/.test(password)) score += 1;
  const label = score <= 1 ? 'Weak' : score === 2 ? 'Good' : 'Strong';
  const barColor = score <= 1 ? 'bg-danger' : score === 2 ? 'bg-warn' : 'bg-ok';
  const textColor = score <= 1 ? 'text-danger' : score === 2 ? 'text-warn' : 'text-ok';
  return (
    <div className="mt-1.5 flex items-center gap-2">
      <div className="flex flex-1 gap-1">
        {[1, 2, 3].map(level => (
          <span
            key={level}
            className={`h-1 flex-1 rounded-full transition-colors ${score >= level ? barColor : 'bg-line-strong'}`}
          />
        ))}
      </div>
      <span className={`text-[11px] font-medium ${textColor}`}>{label}</span>
    </div>
  );
}

export function AuthForm({ initialMode }: { initialMode: Mode }) {
  const router = useRouter();
  const params = useSearchParams();
  const demoRequested = params.get('demo') === '1';

  const [mode, setMode] = useState<Mode>(initialMode);
  const [signinMethod, setSigninMethod] = useState<'password' | 'otp'>('password');
  const [accountType, setAccountType] = useState<'personal' | 'company'>('personal');
  const [companyStep, setCompanyStep] = useState<1 | 2>(1);

  const [fullName, setFullName] = useState('');
  const [jobTitle, setJobTitle] = useState('');
  const [companyName, setCompanyName] = useState('');
  const [industry, setIndustry] = useState('Technology');
  const [teamSize, setTeamSize] = useState('11-50');
  const [slug, setSlug] = useState('');
  const [slugTouched, setSlugTouched] = useState(false);
  const [claimDomain, setClaimDomain] = useState(true);
  const [email, setEmail] = useState('');
  const [domainMatch, setDomainMatch] = useState<CompanyDomainLookupDTO | null>(null);
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);

  // OTP state
  const [otpSent, setOtpSent] = useState(false);
  const [otpCode, setOtpCode] = useState('');
  const [otpCooldown, setOtpCooldown] = useState(0);

  const [fieldErrors, setFieldErrors] = useState<Partial<Record<FieldName, string>>>({});
  const [loading, setLoading] = useState(false);
  const [demoLoading, setDemoLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [verifyEmailSentTo, setVerifyEmailSentTo] = useState<string | null>(null);
  const demoStarted = useRef(false);

  // Server configuration state for production resiliency
  const [showServerConfig, setShowServerConfig] = useState(false);
  const [customApiUrl, setCustomApiUrl] = useState('');
  const [currentApiUrl, setCurrentApiUrl] = useState('');
  const [testingConnection, setTestingConnection] = useState(false);
  const [testFeedback, setTestFeedback] = useState<{ ok: boolean; message: string } | null>(null);

  useEffect(() => {
    const id = setTimeout(() => {
      const base = ApiClient.getBaseUrl();
      setCurrentApiUrl(base);
      setCustomApiUrl(base.replace(/\/api\/v1\/?$/, ''));
    }, 0);
    return () => clearTimeout(id);
  }, []);

  useEffect(() => {
    if (otpCooldown <= 0) return;
    const t = setTimeout(() => setOtpCooldown(c => Math.max(0, c - 1)), 1000);
    return () => clearTimeout(t);
  }, [otpCooldown]);

  const setFieldError = (name: FieldName, msg?: string) => {
    setFieldErrors(prev => {
      if (!msg) {
        const next = { ...prev };
        delete next[name];
        return next;
      }
      return { ...prev, [name]: msg };
    });
  };

  const validateEmailVal = (val: string): string | undefined => {
    const v = val.trim();
    if (!v) return 'Email address is required.';
    if (!EMAIL_RE.test(v)) return 'Enter a valid email address.';
    return undefined;
  };

  const validatePasswordVal = (val: string, isSignup: boolean): string | undefined => {
    if (!val) return 'Password is required.';
    if (isSignup && val.length < 8) return 'Password must be at least 8 characters.';
    if (isSignup && (!/[A-Za-z]/.test(val) || !/[0-9]/.test(val))) {
      return 'Include at least 1 letter and 1 number.';
    }
    return undefined;
  };

  const saveAndTestServerUrl = async () => {
    if (!customApiUrl.trim()) return;
    setTestingConnection(true);
    setTestFeedback(null);
    const testResult = await ApiClient.testConnection(customApiUrl);
    setTestingConnection(false);
    if (testResult.ok) {
      ApiClient.setBaseUrl(customApiUrl);
      const newUrl = ApiClient.getBaseUrl();
      setCurrentApiUrl(newUrl);
      setTestFeedback({ ok: true, message: `Connected to ${newUrl}!` });
      setError(null);
    } else {
      setTestFeedback({
        ok: false,
        message: testResult.error ? `Could not reach ${customApiUrl}: ${testResult.error}` : `Could not reach ${customApiUrl}.`,
      });
    }
  };

  useEffect(() => {
    const existing = loadSession();
    if (!demoRequested && existing && ApiClient.getToken()) {
      router.replace(portalHomeForSession(existing));
    }
  }, [router, demoRequested]);

  useEffect(() => {
    if (mode === 'forgot') return;
    const trimmed = email.trim();
    const atIdx = trimmed.indexOf('@');
    if (atIdx < 1 || !trimmed.slice(atIdx + 1).includes('.')) {
      const clearId = setTimeout(() => setDomainMatch(null), 0);
      return () => clearTimeout(clearId);
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      ApiClient.lookupCompanyByEmail(trimmed)
        .then(res => {
          if (!cancelled) setDomainMatch(res);
        })
        .catch(() => {
          if (!cancelled) setDomainMatch(null);
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [email, mode]);

  const startDemo = async () => {
    setError(null);
    setDemoLoading(true);
    try {
      await ApiClient.logout();
      const token = await ApiClient.ensureSession();
      if (!token) throw new Error('The demo workspace is not available right now. Please try again in a moment.');
      const session = await establishSession('demo@docmind.app', 'Demo user');
      saveSession({ ...session, email: 'Demo workspace', fullName: 'Demo user' });
      router.push('/app/');
    } catch (err) {
      setDemoLoading(false);
      setError(friendlyError(err, 'Could not open the demo workspace.'));
    }
  };

  useEffect(() => {
    if (demoRequested && !demoStarted.current) {
      demoStarted.current = true;
      void startDemo();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [demoRequested]);

  const switchMode = (next: Mode) => {
    setMode(next);
    setCompanyStep(1);
    setOtpSent(false);
    setOtpCode('');
    setFieldErrors({});
    setError(null);
    setNotice(null);
    setVerifyEmailSentTo(null);
    router.replace(next === 'signup' ? '/signup/' : '/login/');
  };

  const handleSendOtp = async (targetEmail: string, purpose: 'login' | 'verify_email') => {
    const emailErr = validateEmailVal(targetEmail);
    if (emailErr) {
      setFieldError('email', emailErr);
      return;
    }
    setError(null);
    setNotice(null);
    setLoading(true);
    try {
      await ApiClient.sendOtp(targetEmail.trim(), purpose);
      setOtpSent(true);
      setOtpCooldown(30);
      setNotice(`6-digit OTP sent to ${targetEmail.trim()}. Check your inbox (valid 10 min).`);
    } catch (err) {
      setError(friendlyError(err, 'Could not send OTP right now.'));
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyOtp = async (targetEmail: string, purpose: 'login' | 'verify_email') => {
    if (!/^\d{6}$/.test(otpCode.trim())) {
      setFieldError('otp', 'Enter the 6-digit numeric code.');
      return;
    }
    setError(null);
    setLoading(true);
    try {
      await ApiClient.verifyOtp(targetEmail.trim(), otpCode.trim(), purpose);
      const session = await establishSession(targetEmail.trim(), fullName.trim() || undefined);
      router.push(portalHomeForSession(session));
    } catch (err) {
      setLoading(false);
      setError(friendlyError(err, 'Invalid or expired 6-digit OTP.'));
    }
  };

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);

    if (mode === 'forgot') {
      const emailErr = validateEmailVal(email);
      if (emailErr) return setFieldError('email', emailErr);
      setLoading(true);
      try {
        await ApiClient.forgotPassword(email.trim());
      } catch {
        // Uniform response
      }
      setLoading(false);
      setNotice('If an account exists for that address, a reset link is on its way. It works once and expires in 60 minutes.');
      return;
    }

    if (mode === 'signin' && signinMethod === 'otp') {
      if (!otpSent) {
        await handleSendOtp(email, 'login');
      } else {
        await handleVerifyOtp(email, 'login');
      }
      return;
    }

    if (mode === 'signup') {
      if (accountType === 'company' && companyStep === 1) {
        const cErr = !companyName.trim() || companyName.trim().length < 2 ? 'Enter your company name (min 2 chars).' : undefined;
        const resolvedSlug = (slug || slugify(companyName)).trim();
        const sErr = !resolvedSlug || !SLUG_RE.test(resolvedSlug) ? 'Use lowercase letters, numbers, and hyphens only.' : undefined;
        setFieldError('companyName', cErr);
        setFieldError('slug', sErr);
        if (cErr || sErr) return;
        setCompanyStep(2);
        return;
      }

      const fnErr = !fullName.trim() || fullName.trim().length < 2 ? 'Enter your full name (min 2 chars).' : undefined;
      const emErr = validateEmailVal(email);
      const pwErr = validatePasswordVal(password, true);
      const cpwErr = password !== confirmPassword ? 'Passwords do not match.' : undefined;
      setFieldError('fullName', fnErr);
      setFieldError('email', emErr);
      setFieldError('password', pwErr);
      setFieldError('confirmPassword', cpwErr);
      if (fnErr || emErr || pwErr || cpwErr) return;

      setLoading(true);
      try {
        const deptNote =
          accountType === 'company'
            ? `${industry} · ${teamSize} team${jobTitle.trim() ? ` · ${jobTitle.trim()}` : ''}`
            : undefined;
        await ApiClient.register(email.trim(), password, {
          account_type: accountType,
          ...(accountType === 'company'
            ? {
                company_name: companyName.trim(),
                company_slug: slug || slugify(companyName) || 'company',
                claim_domain: claimDomain,
                department_note: deptNote,
              }
            : {}),
        });
        try {
          await ApiClient.login(email.trim(), password);
          const session = await establishSession(email.trim(), fullName.trim());
          router.push(portalHomeForSession(session));
        } catch {
          setLoading(false);
          setOtpCooldown(30);
          setVerifyEmailSentTo(email.trim());
        }
      } catch (err) {
        setLoading(false);
        setError(friendlyError(err, 'Could not create your account.'));
      }
      return;
    }

    // Standard password sign-in
    const emErr = validateEmailVal(email);
    const pwErr = !password ? 'Enter your password.' : undefined;
    setFieldError('email', emErr);
    setFieldError('password', pwErr);
    if (emErr || pwErr) return;

    setLoading(true);
    try {
      await ApiClient.login(email.trim(), password);
      const session = await establishSession(email.trim());
      router.push(portalHomeForSession(session));
    } catch (err) {
      setLoading(false);
      setError(friendlyError(err, 'Could not sign in. Check your email and password.'));
    }
  };

  /* ---------- Verification pending (with 6-digit Email OTP!) ---------- */
  if (verifyEmailSentTo) {
    const verificationHeading =
      accountType === 'company' ? 'Verify your company email' : 'Verify your email with OTP';

    return (
      <div className="anim-rise space-y-4">
        <div className="inline-flex size-10 items-center justify-center rounded-full bg-ok-soft text-ok">
          <Icon name="mail" className="size-5" />
        </div>
        <div>
          <h1 className="text-xl font-semibold tracking-tight">{verificationHeading}</h1>
          <p className="mt-1 text-sm text-muted">
            We sent a 6-digit OTP and verification link to <span className="font-medium text-fg">{verifyEmailSentTo}</span>.
          </p>
        </div>

        {error && (
          <div role="alert" className="rounded-lg bg-danger-soft px-3.5 py-2.5 text-sm text-danger">
            {error}
          </div>
        )}
        {notice && (
          <div role="status" className="rounded-lg bg-ok-soft px-3.5 py-2.5 text-sm text-ok">
            {notice}
          </div>
        )}

        <form
          onSubmit={e => {
            e.preventDefault();
            void handleVerifyOtp(verifyEmailSentTo, 'verify_email');
          }}
          className="space-y-3"
        >
          <Field label="6-Digit Email OTP" htmlFor="verify-otp" error={fieldErrors.otp}>
            <input
              id="verify-otp"
              type="text"
              inputMode="numeric"
              maxLength={6}
              placeholder="123456"
              value={otpCode}
              onChange={e => {
                setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6));
                setFieldError('otp', undefined);
              }}
              className={`${inputClass} text-center font-mono text-lg tracking-[0.4em]`}
            />
          </Field>
          <Button type="submit" className="w-full" size="lg" disabled={loading || otpCode.length !== 6}>
            {loading && <Spinner />}
            Verify OTP &amp; Continue
          </Button>
        </form>

        <div className="flex items-center justify-between pt-1 text-xs">
          <button
            type="button"
            disabled={otpCooldown > 0 || loading}
            onClick={() => void handleSendOtp(verifyEmailSentTo, 'verify_email')}
            className="font-medium text-fg underline underline-offset-2 disabled:opacity-50"
          >
            {otpCooldown > 0 ? `Resend OTP in ${otpCooldown}s` : 'Resend 6-digit OTP'}
          </button>
          <button
            type="button"
            onClick={() => switchMode('signin')}
            className="text-muted underline underline-offset-2 hover:text-fg"
          >
            Back to sign in
          </button>
        </div>
      </div>
    );
  }

  /* ---------- Demo in progress ---------- */
  if (demoRequested && (demoLoading || (!error && !loading))) {
    return (
      <div className="anim-rise text-center">
        <Spinner className="mx-auto size-6 text-fg" />
        <p className="mt-4 text-sm text-muted">Opening the demo workspace&hellip;</p>
      </div>
    );
  }

  const title = mode === 'signin' ? 'Sign in to DocMind' : mode === 'signup' ? 'Create your workspace' : 'Reset your password';
  const subtitle =
    mode === 'signin'
      ? signinMethod === 'otp'
        ? 'Sign in securely with a 6-digit code sent to your email.'
        : 'Welcome back. Pick up where you left off.'
      : mode === 'signup'
        ? accountType === 'company'
          ? companyStep === 1
            ? 'Step 1 of 2 — Company details & portal URL.'
            : 'Step 2 of 2 — Admin account & security.'
          : 'Free plan: 20 docs & 100 questions/mo. No card needed.'
        : 'Enter your email and we will send a link that works once.';

  return (
    <div className="anim-rise">
      {mode !== 'forgot' && (
        <div className="mb-3.5 grid grid-cols-2 rounded-xl border border-line bg-surface-2 p-1" role="tablist" aria-label="Authentication mode">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'signin'}
            onClick={() => switchMode('signin')}
            className={`rounded-lg py-1.5 text-sm font-medium transition-all ${
              mode === 'signin' ? 'bg-surface text-fg shadow-sm' : 'text-muted hover:text-fg'
            }`}
          >
            Sign in
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'signup'}
            onClick={() => switchMode('signup')}
            className={`rounded-lg py-1.5 text-sm font-medium transition-all ${
              mode === 'signup' ? 'bg-surface text-fg shadow-sm' : 'text-muted hover:text-fg'
            }`}
          >
            Create account
          </button>
        </div>
      )}

      <h1 className="text-[1.45rem] font-semibold leading-tight tracking-[-0.02em]">{title}</h1>
      <p className="mt-1 text-sm text-muted">{subtitle}</p>

      <form onSubmit={onSubmit} className="mt-4 space-y-3" noValidate>
        {error && (
          <div role="alert" className="rounded-lg bg-danger-soft px-3.5 py-2.5 text-sm text-danger space-y-2">
            <div className="flex items-start gap-2.5">
              <Icon name="alert" className="mt-0.5 size-4 shrink-0" />
              <div className="flex-1">
                <span>{error}</span>
                {error.includes('Cannot reach the DocMind server') && (
                  <div className="mt-1">
                    <button
                      type="button"
                      onClick={() => setShowServerConfig(prev => !prev)}
                      className="text-xs font-semibold underline hover:opacity-80"
                    >
                      {showServerConfig ? 'Hide server settings' : 'Configure API server URL →'}
                    </button>
                  </div>
                )}
              </div>
            </div>

            {error.includes('Cannot reach the DocMind server') && showServerConfig && (
              <div className="rounded-md border border-danger/30 bg-bg p-3 text-fg space-y-2 mt-2">
                <div className="text-xs text-muted">
                  Current API Target: <code className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] text-fg border border-line-strong">{currentApiUrl}</code>
                </div>
                <div className="flex gap-2">
                  <input
                    type="url"
                    value={customApiUrl}
                    onChange={e => setCustomApiUrl(e.target.value)}
                    placeholder="https://api.yourdomain.com"
                    className="h-8 flex-1 rounded border border-border bg-surface px-2.5 font-mono text-xs text-fg focus:outline-none focus:ring-1 focus:ring-brand"
                  />
                  <Button type="button" size="sm" variant="secondary" onClick={saveAndTestServerUrl} disabled={testingConnection}>
                    {testingConnection ? 'Testing…' : 'Save & Connect'}
                  </Button>
                </div>
                {testFeedback && (
                  <p className={`text-xs ${testFeedback.ok ? 'text-ok font-medium' : 'text-danger'}`}>
                    {testFeedback.message}
                  </p>
                )}
              </div>
            )}
          </div>
        )}
        {notice && (
          <div role="status" className="flex items-start gap-2.5 rounded-lg bg-ok-soft px-3.5 py-2.5 text-sm text-ok">
            <Icon name="check" className="mt-0.5 size-4 shrink-0" strokeWidth={2.2} />
            <span>{notice}</span>
          </div>
        )}

        {mode === 'signin' && (
          <div className="flex items-center gap-2 text-xs">
            <button
              type="button"
              onClick={() => {
                setSigninMethod('password');
                setOtpSent(false);
                setError(null);
                setNotice(null);
              }}
              className={`rounded-full px-3 py-1 font-medium transition-colors ${
                signinMethod === 'password' ? 'bg-brand text-brand-fg' : 'bg-surface-2 text-muted hover:text-fg'
              }`}
            >
              Password
            </button>
            <button
              type="button"
              onClick={() => {
                setSigninMethod('otp');
                setError(null);
                setNotice(null);
              }}
              className={`rounded-full px-3 py-1 font-medium transition-colors ${
                signinMethod === 'otp' ? 'bg-brand text-brand-fg' : 'bg-surface-2 text-muted hover:text-fg'
              }`}
            >
              Email OTP
            </button>
          </div>
        )}

        {mode === 'signup' && (
          <div>
            <div className="grid grid-cols-2 gap-2">
              {(
                [
                  { id: 'personal', label: 'Personal', icon: 'user', desc: 'Private docs' },
                  { id: 'company', label: 'Company', icon: 'building', desc: 'Team portal' },
                ] as const
              ).map(opt => (
                <label
                  key={opt.id}
                  className={`flex cursor-pointer items-center gap-2.5 rounded-xl border px-3 py-2 transition-colors ${
                    accountType === opt.id ? 'border-fg bg-surface ring-1 ring-fg' : 'border-line-strong bg-surface hover:bg-surface-2'
                  }`}
                >
                  <input
                    type="radio"
                    name="account-type"
                    value={opt.id}
                    checked={accountType === opt.id}
                    onChange={() => {
                      setAccountType(opt.id);
                      setCompanyStep(1);
                      setFieldErrors({});
                      setError(null);
                    }}
                    className="sr-only"
                  />
                  <Icon name={opt.icon} className="size-4 shrink-0 text-muted" />
                  <span className="min-w-0">
                    <span className="block text-sm font-semibold leading-tight">{opt.label}</span>
                    <span className="block text-[11px] text-muted leading-tight">{opt.desc}</span>
                  </span>
                </label>
              ))}
            </div>
            {accountType === 'company' && (
              <div className="mt-2 flex items-center gap-1.5">
                <span className={`h-1 flex-1 rounded-full ${companyStep >= 1 ? 'bg-brand' : 'bg-line-strong'}`} />
                <span className={`h-1 flex-1 rounded-full ${companyStep >= 2 ? 'bg-brand' : 'bg-line-strong'}`} />
              </div>
            )}
          </div>
        )}

        {/* Company Step 1: Workspace Details */}
        {mode === 'signup' && accountType === 'company' && companyStep === 1 && (
          <>
            <Field label="Company name" htmlFor="company" error={fieldErrors.companyName}>
              <input
                id="company"
                type="text"
                autoComplete="organization"
                placeholder="Infosys Ltd."
                value={companyName}
                onChange={e => {
                  setCompanyName(e.target.value);
                  setFieldError('companyName', undefined);
                  if (!slugTouched) {
                    setSlug(slugify(e.target.value));
                    setFieldError('slug', undefined);
                  }
                }}
                className={inputClass}
              />
            </Field>
            <Field
              label="Company Portal URL"
              htmlFor="slug"
              error={fieldErrors.slug}
              hint={`Shareable link: /${slug || 'your-company'}/`}
            >
              <div className="flex h-10 items-center rounded-lg border border-line-strong bg-surface px-3 text-sm focus-within:border-fg focus-within:ring-2 focus-within:ring-fg/15">
                <span className="text-faint">/</span>
                <input
                  id="slug"
                  type="text"
                  value={slug}
                  onChange={e => {
                    setSlugTouched(true);
                    const s = slugify(e.target.value);
                    setSlug(s);
                    setFieldError('slug', undefined);
                  }}
                  placeholder="infosys"
                  className="ml-0.5 w-full bg-transparent outline-none"
                />
                <span className="text-faint">/</span>
              </div>
            </Field>
            <div className="grid grid-cols-2 gap-2.5">
              <Field label="Industry" htmlFor="industry">
                <select id="industry" value={industry} onChange={e => setIndustry(e.target.value)} className={inputClass}>
                  <option value="Technology">Technology</option>
                  <option value="Finance">Finance</option>
                  <option value="Healthcare">Healthcare</option>
                  <option value="Legal">Legal</option>
                  <option value="Education">Education</option>
                  <option value="Retail">Retail</option>
                  <option value="Other">Other</option>
                </select>
              </Field>
              <Field label="Team size" htmlFor="teamSize">
                <select id="teamSize" value={teamSize} onChange={e => setTeamSize(e.target.value)} className={inputClass}>
                  <option value="1-10">1 – 10</option>
                  <option value="11-50">11 – 50</option>
                  <option value="51-200">51 – 200</option>
                  <option value="201-1000">201 – 1,000</option>
                  <option value="1000+">1,000+</option>
                </select>
              </Field>
            </div>
            <label className="flex cursor-pointer items-center gap-2.5 rounded-xl border border-line bg-surface-2/50 px-3 py-2 text-xs">
              <input
                type="checkbox"
                checked={claimDomain}
                onChange={e => setClaimDomain(e.target.checked)}
                className="size-4 rounded border-line-strong"
              />
              <span className="text-muted">
                Associate corporate domain with <strong className="text-fg">/{slug || 'your-company'}/</strong>
              </span>
            </label>
          </>
        )}

        {/* Personal Signup OR Company Step 2 OR Sign In / Forgot */}
        {(mode !== 'signup' || accountType === 'personal' || companyStep === 2) && (
          <>
            {mode === 'signup' && (
              <div className={accountType === 'company' ? 'grid grid-cols-2 gap-2.5' : ''}>
                <Field label="Full name" htmlFor="fullName" error={fieldErrors.fullName}>
                  <input
                    id="fullName"
                    type="text"
                    autoComplete="name"
                    placeholder="Rohan Mane"
                    value={fullName}
                    onChange={e => {
                      setFullName(e.target.value);
                      setFieldError('fullName', undefined);
                    }}
                    className={inputClass}
                  />
                </Field>
                {accountType === 'company' && (
                  <Field label="Job title (optional)" htmlFor="jobTitle">
                    <input
                      id="jobTitle"
                      type="text"
                      placeholder="IT Admin"
                      value={jobTitle}
                      onChange={e => setJobTitle(e.target.value)}
                      className={inputClass}
                    />
                  </Field>
                )}
              </div>
            )}

            <Field
              label={accountType === 'company' && mode === 'signup' ? 'Company admin work email' : 'Email'}
              htmlFor="email"
              error={fieldErrors.email}
            >
              <input
                id="email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={e => {
                  setEmail(e.target.value);
                  setFieldError('email', undefined);
                }}
                onBlur={() => {
                  if (email.trim()) setFieldError('email', validateEmailVal(email));
                }}
                placeholder={mode === 'signup' && accountType === 'company' ? 'admin@company.com' : 'you@example.com'}
                className={inputClass}
              />
              {domainMatch?.matched && domainMatch.company_name && (
                <div className="mt-1.5 flex items-center justify-between gap-2 rounded-lg border border-ok/30 bg-ok-soft px-3 py-1.5 text-xs text-fg">
                  <div className="flex min-w-0 items-center gap-2">
                    <Icon name="building" className="size-3.5 shrink-0 text-ok" />
                    <span className="truncate">
                      Portal: <strong>{domainMatch.company_name}</strong>
                    </span>
                  </div>
                  {domainMatch.slug && (
                    <Link
                      href={`/${domainMatch.slug}/?email=${encodeURIComponent(email.trim())}`}
                      className="shrink-0 font-semibold underline underline-offset-2 hover:no-underline"
                    >
                      Open /{domainMatch.slug}/
                    </Link>
                  )}
                </div>
              )}
            </Field>

            {mode === 'signin' && signinMethod === 'otp' && otpSent && (
              <Field
                label="6-Digit Email OTP"
                htmlFor="signin-otp"
                error={fieldErrors.otp}
                action={
                  <button
                    type="button"
                    disabled={otpCooldown > 0 || loading}
                    onClick={() => void handleSendOtp(email, 'login')}
                    className="text-xs font-medium text-muted underline underline-offset-2 hover:text-fg disabled:opacity-50"
                  >
                    {otpCooldown > 0 ? `Resend in ${otpCooldown}s` : 'Resend OTP'}
                  </button>
                }
              >
                <input
                  id="signin-otp"
                  type="text"
                  inputMode="numeric"
                  maxLength={6}
                  placeholder="123456"
                  value={otpCode}
                  onChange={e => {
                    setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6));
                    setFieldError('otp', undefined);
                  }}
                  className={`${inputClass} text-center font-mono text-base tracking-[0.35em]`}
                />
              </Field>
            )}

            {mode !== 'forgot' && !(mode === 'signin' && signinMethod === 'otp') && (
              <div className={mode === 'signup' ? 'grid grid-cols-2 gap-2.5' : ''}>
                <Field
                  label="Password"
                  htmlFor="password"
                  error={fieldErrors.password}
                  action={
                    mode === 'signin' ? (
                      <button
                        type="button"
                        onClick={() => switchMode('forgot')}
                        className="text-xs font-medium text-muted underline-offset-2 hover:text-fg hover:underline"
                      >
                        Forgot password?
                      </button>
                    ) : undefined
                  }
                >
                  <div className="relative">
                    <input
                      id="password"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete={mode === 'signup' ? 'new-password' : 'current-password'}
                      placeholder={mode === 'signup' ? 'Min 8 chars' : '••••••••'}
                      value={password}
                      onChange={e => {
                        setPassword(e.target.value);
                        setFieldError('password', undefined);
                        if (mode === 'signup' && confirmPassword && e.target.value === confirmPassword) {
                          setFieldError('confirmPassword', undefined);
                        }
                      }}
                      className={`${inputClass} pr-14`}
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword(s => !s)}
                      aria-pressed={showPassword}
                      className="absolute inset-y-0 right-1.5 my-auto h-7 rounded px-1.5 text-xs font-medium text-muted hover:text-fg"
                    >
                      {showPassword ? 'Hide' : 'Show'}
                    </button>
                  </div>
                  {mode === 'signup' && <PasswordStrength password={password} />}
                </Field>

                {mode === 'signup' && (
                  <Field label="Confirm password" htmlFor="confirmPassword" error={fieldErrors.confirmPassword}>
                    <input
                      id="confirmPassword"
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="new-password"
                      placeholder="Re-enter"
                      value={confirmPassword}
                      onChange={e => {
                        setConfirmPassword(e.target.value);
                        setFieldError(
                          'confirmPassword',
                          e.target.value && e.target.value !== password ? 'Passwords do not match.' : undefined,
                        );
                      }}
                      className={inputClass}
                    />
                  </Field>
                )}
              </div>
            )}
          </>
        )}

        <div className="flex gap-2 pt-0.5">
          {mode === 'signup' && accountType === 'company' && companyStep === 2 && (
            <Button type="button" variant="secondary" size="lg" onClick={() => setCompanyStep(1)} disabled={loading}>
              Back
            </Button>
          )}
          <Button type="submit" size="lg" className="w-full" disabled={loading}>
            {loading && <Spinner />}
            {mode === 'signin'
              ? signinMethod === 'otp'
                ? otpSent
                  ? 'Verify OTP & Sign in'
                  : 'Send 6-digit OTP'
                : 'Sign in'
              : mode === 'signup'
                ? accountType === 'company' && companyStep === 1
                  ? 'Continue →'
                  : 'Create account'
                : 'Send reset link'}
          </Button>
        </div>
      </form>

      {mode === 'forgot' && (
        <div className="mt-4 text-center text-sm text-muted">
          <button type="button" onClick={() => switchMode('signin')} className="font-medium text-fg underline underline-offset-2">
            Back to sign in
          </button>
        </div>
      )}

      {mode !== 'forgot' && (
        <div className="mt-3.5 border-t border-line pt-3.5">
          <Button variant="secondary" className="w-full" onClick={startDemo} disabled={demoLoading || loading}>
            {demoLoading && <Spinner />}
            <Icon name="sparkles" className="size-4 text-brand" />
            Try live demo workspace
          </Button>
        </div>
      )}
    </div>
  );
}
