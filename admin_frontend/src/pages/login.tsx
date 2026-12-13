/**
 * @file login.tsx
 * @description Login page (`/login`): a sign-in card over an animated
 * circuit-board background. All state and behaviour live in {@link useLoginLogic};
 * this file is presentation only.
 */
import useLoginLogic from '../utilities/login_utilities'

/** Shared Tailwind classes of the text inputs. */
const fieldClass =
    'border border-rule bg-white px-3 py-2 text-[13px] text-neutral-800 outline-none transition-colors placeholder:text-neutral-400 focus:border-crimson focus:ring-1 focus:ring-crimson disabled:cursor-not-allowed disabled:bg-neutral-50 disabled:text-muted'

/** Shared Tailwind classes of the field labels. */
const labelClass = 'font-mono text-[10.5px] uppercase tracking-[0.08em] text-muted'

/*
 * Signal traces.
 *
 * This is a department of Electrical and Computer Engineering, so the ambient
 * motion is a circuit board: orthogonal routes with 45-degree bends, the way
 * real PCB traces are laid out, with pulses travelling along them.
 *
 * Each entry is [path, seconds, delay]. Durations are deliberately uneven and
 * not multiples of each other, so the pulses never fall into a visible
 * lockstep -- which is the thing that makes ambient motion read as decoration.
 */
const TRACES: [string, number, number][] = [
    ['M -60 120 H 240 L 300 180 H 560 L 620 120 H 900 L 960 180 H 1260', 9, 0],
    ['M -60 320 H 180 L 240 260 H 420 L 480 320 H 780 L 840 380 H 1260', 13, 2.4],
    ['M -60 520 H 320 L 380 460 H 660 L 720 520 H 1260', 11, 5.1],
    ['M -60 690 H 200 L 260 630 H 540 L 600 690 H 880 L 940 630 H 1260', 15, 1.2],
    ['M 150 -60 V 200 L 210 260 V 520 L 150 580 V 860', 17, 3.6],
    ['M 1050 -60 V 240 L 990 300 V 560 L 1050 620 V 860', 12, 6.3],
]

// Solder pads, sitting where traces change direction.
const PADS: [number, number][] = [
    [300, 180], [620, 120], [960, 180],
    [240, 260], [480, 320], [840, 380],
    [380, 460], [720, 520],
    [260, 630], [600, 690], [940, 630],
    [210, 260], [150, 580], [990, 300], [1050, 620],
]

/**
 * Decorative, non-interactive SVG background: static traces, a pulse running along
 * each trace, and blinking pads. Hidden from assistive technology (`aria-hidden`).
 * Animation classes are defined in the <style> block of {@link Login}.
 */
const CircuitField = () => (
    <div aria-hidden className='pointer-events-none absolute inset-0 overflow-hidden'>
        <svg
            className='h-full w-full'
            viewBox='0 0 1200 800'
            preserveAspectRatio='xMidYMid slice'
            fill='none'
        >
            {/* The routes themselves: always visible, very quiet. */}
            {TRACES.map(([d], i) => (
                <path
                    key={`t${i}`}
                    d={d}
                    stroke='currentColor'
                    strokeWidth='1'
                    className='text-neutral-300'
                    opacity='0.55'
                />
            ))}

            {/* The pulse. pathLength normalises every route to 1000 units so a
                single dash length reads the same on a short trace and a long
                one -- without it the pulse looks stretched on the long routes. */}
            {TRACES.map(([d, dur, delay], i) => (
                <path
                    key={`p${i}`}
                    d={d}
                    pathLength={1000}
                    stroke='var(--color-crimson, #9b1b30)'
                    strokeWidth='1.75'
                    strokeLinecap='round'
                    className='trace-pulse'
                    style={{ animationDuration: `${dur}s`, animationDelay: `${delay}s` }}
                />
            ))}

            {/* Pads blink with staggered delays (7 different offsets) so they don't flash together. */}
            {PADS.map(([cx, cy], i) => (
                <circle
                    key={`c${i}`}
                    cx={cx}
                    cy={cy}
                    r='2.5'
                    fill='var(--color-crimson, #9b1b30)'
                    className='trace-pad'
                    style={{ animationDelay: `${(i % 7) * 0.9}s` }}
                />
            ))}
        </svg>
    </div>
)

/** The login page component (default export, routed at /login). */
const Login = () => {
    const {
        username,
        setUsername,
        password,
        setPassword,
        errorMsg,
        setErrorMsg,
        isLoading,
        userRef,
        errRef,
        handleSubmit
    } = useLoginLogic()

    return (
        // Full-height backdrop with a faint 28px grid drawn by two linear gradients.
        <div
            className='relative flex min-h-screen items-center justify-center overflow-hidden bg-neutral-50 px-6 py-12'
            style={{
                backgroundImage:
                    'linear-gradient(to right, rgba(0,0,0,0.035) 1px, transparent 1px), linear-gradient(to bottom, rgba(0,0,0,0.035) 1px, transparent 1px)',
                backgroundSize: '28px 28px'
            }}
        >
            {/*
              Keyframes live here rather than in a Tailwind config so the
              animation works whether or not the theme is compiling -- and so
              this file is self-contained. Motion is disabled entirely under
              prefers-reduced-motion; the traces stay, they just stop pulsing.
            */}
            <style>{`
                .trace-pulse {
                    stroke-dasharray: 38 1000;
                    stroke-dashoffset: 1038;
                    opacity: 0.85;
                    animation-name: trace-run;
                    animation-timing-function: linear;
                    animation-iteration-count: infinite;
                }
                @keyframes trace-run {
                    from { stroke-dashoffset: 1038; }
                    to   { stroke-dashoffset: 0; }
                }
                .trace-pad {
                    opacity: 0.18;
                    animation: pad-blink 6s ease-in-out infinite;
                }
                @keyframes pad-blink {
                    0%, 100% { opacity: 0.14; }
                    50%      { opacity: 0.42; }
                }
                .card-enter {
                    animation: card-in 520ms cubic-bezier(0.22, 1, 0.36, 1) both;
                }
                @keyframes card-in {
                    from { opacity: 0; transform: translateY(10px); }
                    to   { opacity: 1; transform: none; }
                }
                @media (prefers-reduced-motion: reduce) {
                    .trace-pulse, .trace-pad, .card-enter { animation: none; }
                    .trace-pulse { opacity: 0.35; stroke-dasharray: none; stroke-dashoffset: 0; }
                    .card-enter { opacity: 1; transform: none; }
                }
            `}</style>

            <CircuitField />

            {/* Sign-in card. */}
            <div className='card-enter relative w-full max-w-sm border border-rule bg-white shadow-[0_1px_2px_rgba(0,0,0,0.04),0_16px_32px_-20px_rgba(0,0,0,0.25)]'>
                <div className='h-[3px] w-full bg-crimson' />

                <div className='px-8 pt-7 pb-8'>
                    <div className='text-center'>
                        <h1 className='font-mono text-[13px] uppercase tracking-[0.16em] text-crimson'>
                            Σύνδεση
                        </h1>
                        <p className='mt-2 text-[12px] text-muted'>Σελίδα Διαχείρισης Chatbot</p>
                    </div>

                    <div aria-hidden className='mt-6 h-px w-full bg-rule' />

                    {/* Error message: tabIndex -1 lets the hook focus it programmatically. */}
                    {errorMsg && (
                        <p
                            ref={errRef}
                            tabIndex={-1}
                            role='alert'
                            aria-live='assertive'
                            className='mt-6 border-l-2 border-crimson bg-crimson/5 px-3 py-2 text-[12.5px] leading-relaxed text-crimson outline-none'
                        >
                            {errorMsg}
                        </p>
                    )}

                    <form onSubmit={handleSubmit} className='mt-6 grid gap-5'>
                        <div className='grid gap-1.5'>
                            <label htmlFor='username' className={labelClass}>
                                Username
                            </label>
                            <input
                                type='text'
                                name='username'
                                id='username'
                                autoComplete='username'
                                required
                                disabled={isLoading}
                                aria-invalid={!!errorMsg}
                                ref={userRef}
                                value={username}
                                onChange={(e) => {
                                    setUsername(e.target.value)
                                    // Typing again clears a stale error.
                                    if (errorMsg) setErrorMsg('')
                                }}
                                placeholder='Enter your username'
                                className={fieldClass}
                            />
                        </div>

                        <div className='grid gap-1.5'>
                            <label htmlFor='password' className={labelClass}>
                                Password
                            </label>
                            <input
                                type='password'
                                name='password'
                                id='password'
                                autoComplete='current-password'
                                required
                                disabled={isLoading}
                                aria-invalid={!!errorMsg}
                                value={password}
                                onChange={(e) => {
                                    setPassword(e.target.value)
                                    if (errorMsg) setErrorMsg('')
                                }}
                                placeholder='Enter your password'
                                className={fieldClass}
                            />
                        </div>

                        {/*
                          "Submit" named the mechanism. A control should say what
                          happens when you use it, and keep that name through the
                          whole flow -- so the button says Σύνδεση, the heading
                          says Σύνδεση, and the busy state says Σύνδεση...
                        */}
                        <button
                            type='submit'
                            disabled={isLoading}
                            className='group mt-1 flex items-center justify-center gap-2 bg-crimson py-2.5 font-mono text-[11px] uppercase tracking-[0.1em] text-white transition-all hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-crimson focus-visible:ring-offset-2 active:translate-y-px disabled:cursor-not-allowed disabled:opacity-50'
                        >
                            {isLoading && (
                                <svg
                                    aria-hidden
                                    className='h-3.5 w-3.5 animate-spin'
                                    viewBox='0 0 24 24'
                                    fill='none'
                                >
                                    <circle
                                        cx='12'
                                        cy='12'
                                        r='10'
                                        stroke='currentColor'
                                        strokeWidth='3'
                                        opacity='0.3'
                                    />
                                    <path
                                        d='M12 2a10 10 0 0 1 10 10'
                                        stroke='currentColor'
                                        strokeWidth='3'
                                        strokeLinecap='round'
                                    />
                                </svg>
                            )}
                            {isLoading ? 'Σύνδεση…' : 'Σύνδεση'}
                            {!isLoading && (
                                <span
                                    aria-hidden
                                    className='transition-transform duration-200 group-hover:translate-x-0.5'
                                >
                                    →
                                </span>
                            )}
                        </button>
                    </form>

                    <div aria-hidden className='mt-7 h-px w-full bg-rule' />

                    <p className='mt-4 text-center text-[11.5px] leading-relaxed text-muted'>
                        Δεν έχεις λογαριασμό; Επικοινώνησε με τον διαχειριστή της σελίδας.
                    </p>
                </div>
            </div>
        </div>
    )
}

export default Login
