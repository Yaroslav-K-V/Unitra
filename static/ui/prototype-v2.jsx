// prototype-v2.jsx — Unitra Prototype with Workspace replaced by the Flow editor.
// Reuses Home / Quick / Dashboard / Info / Settings from screens.jsx, FlowApp from flow-app.jsx.

const LS_KEY_V2 = 'unitra-prototype-state-v1';

const DEFAULT_TWEAKS_V2 = /*EDITMODE-BEGIN*/{
  "resultStyle": "classic",
  "useAI": true,
  "hints": true,
  "debug": false,
  "theme": "light",
  "brandBubble": true,
  "accent": "terracotta",
  "density": "comfortable"
}/*EDITMODE-END*/;

// ── Workspace · Flow ─────────────────────────────────────
function WorkspaceFlow({ focus, onFocusConsumed }) {
  return (
    <main className="workspace-flow-host" data-screen-label="Workspace · Flow">
      <FlowApp embedded={true} focus={focus} onFocusConsumed={onFocusConsumed}/>
    </main>
  );
}

// ── Quick · single-node Flow ─────────────────────────────
// Quick is now just a scratch flow living in its own LS slot.
// "Promote to Workspace" copies it into the Workspace LS and navigates there.
function QuickFlow({ onPromote }) {
  return (
    <main className="workspace-flow-host" data-screen-label="Quick · Scratch flow">
      <FlowApp embedded={true} quickMode={true} onPromote={onPromote}/>
    </main>
  );
}

// ── App (V2) ─────────────────────────────────────────────
const SCREEN_FROM_PATH = { '/': 'home', '/home': 'home', '/quick': 'quick', '/workspace': 'workspace', '/dashboard': 'dashboard', '/info': 'info', '/settings': 'settings' };
const PATH_FROM_SCREEN = { home: '/', quick: '/quick', workspace: '/workspace', dashboard: '/dashboard', info: '/info', settings: '/settings' };
const screenFromUrl = () => SCREEN_FROM_PATH[window.location.pathname] || 'home';

function AppV2() {
  const loadState = () => {
    try {
      const s = JSON.parse(localStorage.getItem(LS_KEY_V2) || '{}');
      return { ...DEFAULT_TWEAKS_V2, consoleOpen: false, consoleView: 'cli', shortcutsOpen: false, ...s, screen: screenFromUrl() };
    } catch { return { ...DEFAULT_TWEAKS_V2, screen: screenFromUrl(), consoleOpen: false, consoleView: 'cli', shortcutsOpen: false }; }
  };
  const init = loadState();

  const [screen, setScreen] = React.useState(init.screen);
  const [theme, setTheme] = React.useState(init.theme);
  const [useAI, setUseAI] = React.useState(init.useAI);
  const [hints, setHints] = React.useState(init.hints);
  const [debug, setDebug] = React.useState(init.debug || false);
  const [resultStyle, setResultStyle] = React.useState(init.resultStyle);
  const [brandBubble, setBrandBubble] = React.useState(init.brandBubble);
  const [accent, setAccent] = React.useState(init.accent || 'terracotta');
  const [density, setDensity] = React.useState(init.density || 'comfortable');
  const [consoleOpen, setConsoleOpen] = React.useState(false);
  const [consoleView, setConsoleView] = React.useState(init.consoleView);
  const [shortcutsOpen, setShortcutsOpen] = React.useState(false);
  const [tweaksVisible, setTweaksVisible] = React.useState(false);
  const [isFullscreen, setIsFullscreen] = React.useState(false);
  const [pendingFlowFocus, setPendingFlowFocus] = React.useState(null);
  const [bundleStale, setBundleStale] = React.useState(null);
  const [toastNode, toast] = useToast();

  React.useEffect(() => {
    fetch('/health').then(r => r.json()).then(d => { if (d?.bundle_stale) setBundleStale(d.bundle_stale); }).catch(() => {});
  }, []);

  React.useEffect(() => {
    const onFs = () => setIsFullscreen(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', onFs);
    return () => document.removeEventListener('fullscreenchange', onFs);
  }, []);
  const toggleFullscreen = () => {
    if (document.fullscreenElement) { document.exitFullscreen?.(); }
    else { document.documentElement.requestFullscreen?.(); }
  };

  React.useEffect(() => {
    const s = { screen, theme, useAI, hints, debug, resultStyle, brandBubble, consoleView, accent, density };
    localStorage.setItem(LS_KEY_V2, JSON.stringify(s));
  }, [screen, theme, useAI, hints, debug, resultStyle, brandBubble, consoleView, accent, density]);

  React.useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
  }, [theme]);

  React.useEffect(() => {
    if (accent && accent !== 'terracotta') document.documentElement.setAttribute('data-accent', accent);
    else document.documentElement.removeAttribute('data-accent');
  }, [accent]);

  React.useEffect(() => {
    if (density && density !== 'comfortable') document.documentElement.setAttribute('data-density', density);
    else document.documentElement.removeAttribute('data-density');
  }, [density]);

  React.useEffect(() => {
    const target = PATH_FROM_SCREEN[screen];
    if (target && target !== window.location.pathname) {
      window.history.pushState({ screen }, '', target);
    }
  }, [screen]);

  React.useEffect(() => {
    const onPop = () => setScreen(screenFromUrl());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  React.useEffect(() => {
    const onMsg = (e) => {
      if (!e.data) return;
      if (e.data.type === '__activate_edit_mode') setTweaksVisible(true);
      if (e.data.type === '__deactivate_edit_mode') setTweaksVisible(false);
    };
    window.addEventListener('message', onMsg);
    try { window.parent.postMessage({ type: '__edit_mode_available' }, '*'); } catch {}
    return () => window.removeEventListener('message', onMsg);
  }, []);

  const persistEdit = (edits) => {
    try { window.parent.postMessage({ type: '__edit_mode_set_keys', edits }, '*'); } catch {}
  };

  React.useEffect(() => {
    const onKey = (e) => {
      const meta = e.metaKey || e.ctrlKey;
      if (e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT') return;
      if (e.key === '?') { e.preventDefault(); setShortcutsOpen(v => !v); }
      if (meta && e.key === '`') { e.preventDefault(); setConsoleOpen(v => !v); }
      if (meta && e.key === ',') { e.preventDefault(); setScreen('settings'); }
      if (meta && (e.key === 'k' || e.key === 'K')) { e.preventDefault(); setScreen('quick'); }
      if (meta && (e.key === 'w' || e.key === 'W')) { e.preventDefault(); setScreen('workspace'); }
      if (meta && (e.key === 'd' || e.key === 'D')) { e.preventDefault(); setScreen('dashboard'); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const goScreen = (s) => {
    if (s === 'console') { setConsoleOpen(true); return; }
    setScreen(s);
  };

  const toggleTheme = () => {
    const t = theme === 'dark' ? 'light' : 'dark';
    setTheme(t); persistEdit({ theme: t });
  };

  const renderScreen = () => {
    switch (screen) {
      case 'home':      return <Home onScreen={goScreen}/>;
      case 'quick':     return <QuickFlow onPromote={(wf) => {
          // PromoteDialog already wrote to library; just navigate + focus
          setPendingFlowFocus({ flow: wf.name });
          goScreen('workspace');
        }}/>;
      case 'workspace': return <WorkspaceFlow focus={pendingFlowFocus} onFocusConsumed={() => setPendingFlowFocus(null)}/>;
      case 'dashboard': return <Dashboard
          useAI={useAI}
          resultVariant={resultStyle}
          toast={toast}
          onOpenFlow={(detail) => { setPendingFlowFocus(detail); goScreen('workspace'); }}
        />;
      case 'info':      return <Info onScreen={goScreen}/>;
      case 'settings':  return <Settings
          useAI={useAI}
          onToggleAI={() => { const v = !useAI; setUseAI(v); persistEdit({ useAI: v }); }}
          hints={hints}
          onToggleHints={() => { const v = !hints; setHints(v); persistEdit({ hints: v }); }}
          debug={debug}
          onToggleDebug={() => { const v = !debug; setDebug(v); persistEdit({ debug: v }); }}
          accent={accent}
          onAccent={v => { setAccent(v); persistEdit({ accent: v }); }}
          density={density}
          onDensity={v => { setDensity(v); persistEdit({ density: v }); }}
          toast={toast}
        />;
      default: return <Home onScreen={goScreen}/>;
    }
  };

  const titles = {
    home:'Unitra',
    quick:'Unitra — Quick · Scratch',
    workspace:'Unitra — Workspace · Flow',
    dashboard:'Unitra — Activity',
    info:'Unitra — Info',
    settings:'Unitra — Settings'
  };
  const paths = {
    workspace:'~/payments-service · flow',
    quick:'scratchpad',
    dashboard:'~/payments-service · activity'
  };

  React.useEffect(() => {
    document.title = titles[screen] || 'Unitra';
  }, [screen]);

  return (
    <div className="app-root" data-screen-label={`App · ${screen}`}>
      {bundleStale && (
        <div className="bundle-stale-banner" data-screen-label="Bundle stale banner">
          <strong>UI bundle is out of date.</strong>
          <span className="bundle-stale-file">{bundleStale}</span>
          was edited after the last build. Run <code className="bundle-stale-cmd">npm run build:ui</code> then reload.
          <button type="button" onClick={() => setBundleStale(null)} className="bundle-stale-dismiss" aria-label="Dismiss">×</button>
        </div>
      )}
      <div className="mac-body">
        <Topbar
          screen={screen}
          onScreen={goScreen}
          theme={theme}
          onToggleTheme={toggleTheme}
          onOpenConsole={() => setConsoleOpen(true)}
          onOpenShortcuts={() => setShortcutsOpen(true)}
          onToggleFullscreen={toggleFullscreen}
          isFullscreen={isFullscreen}
        />
        {renderScreen()}
      </div>

      {/* First-run onboarding wizard.  Auto-detects via /api/onboarding/status
          whether to render itself; renders nothing once acknowledged. */}
      <OnboardingWizard onClose={() => {}} onGoto={goScreen}/>

      {tweaksVisible && (
        <TweaksPanelV2
          resultStyle={resultStyle}
          onResultStyle={v => { setResultStyle(v); persistEdit({ resultStyle: v }); }}
          useAI={useAI}
          onUseAI={v => { setUseAI(v); persistEdit({ useAI: v }); }}
          hints={hints}
          onHints={v => { setHints(v); persistEdit({ hints: v }); }}
          theme={theme}
          onTheme={v => { setTheme(v); persistEdit({ theme: v }); }}
          brandBubble={brandBubble}
          onBrandBubble={v => { setBrandBubble(v); persistEdit({ brandBubble: v }); }}
        />
      )}

      <ConsoleOverlay
        open={consoleOpen}
        onClose={() => setConsoleOpen(false)}
        view={consoleView}
        onView={setConsoleView}
      />

      <ShortcutsOverlay open={shortcutsOpen} onClose={() => setShortcutsOpen(false)}/>

      {toastNode}
    </div>
  );
}

function TweaksPanelV2({ resultStyle, onResultStyle, useAI, onUseAI, hints, onHints, theme, onTheme, brandBubble, onBrandBubble }) {
  const Group = ({ label, value, options, onChange }) => (
    <div className="tweaks-group">
      <div className="tweaks-label">{label}</div>
      <div className="tweaks-options">
        {options.map(o => (
          <button key={o.v} className={value === o.v ? 'on' : ''} onClick={() => onChange(o.v)}>{o.l}</button>
        ))}
      </div>
    </div>
  );
  return (
    <div className="tweaks-panel">
      <h4>Tweaks</h4>
      <Group label="Test result style" value={resultStyle} options={[
        {v:'classic',l:'Classic'},{v:'terminal',l:'Terminal'},{v:'cards',l:'Cards'},{v:'timeline',l:'Timeline'},
      ]} onChange={onResultStyle}/>
      <Group label="AI mode" value={useAI?'on':'off'} options={[{v:'on',l:'AI on'},{v:'off',l:'Local only'}]} onChange={v=>onUseAI(v==='on')}/>
      <Group label="Theme" value={theme} options={[{v:'light',l:'Light'},{v:'dark',l:'Dark'}]} onChange={onTheme}/>
      <Group label="Inline hints" value={hints?'on':'off'} options={[{v:'on',l:'Shown'},{v:'off',l:'Hidden'}]} onChange={v=>onHints(v==='on')}/>
      <Group label="Brand bubble" value={brandBubble?'on':'off'} options={[{v:'on',l:'On'},{v:'off',l:'Off'}]} onChange={v=>onBrandBubble(v==='on')}/>
    </div>
  );
}

class AppErrorBoundary extends React.Component {
  constructor(props) { super(props); this.state = { err: null, info: null }; }
  static getDerivedStateFromError(err) { return { err }; }
  componentDidCatch(err, info) {
    this.setState({ err, info });
    try { console.error('AppErrorBoundary caught:', err, info); } catch {}
  }
  reset = () => { this.setState({ err: null, info: null }); };
  reload = () => { try { window.location.reload(); } catch {} };
  render() {
    if (!this.state.err) return this.props.children;
    const e = this.state.err;
    const stack = (this.state.info?.componentStack || '').split('\n').slice(0, 8).join('\n');
    return (
      <div style={{minHeight:'100vh',display:'flex',alignItems:'center',justifyContent:'center',padding:24,background:'var(--bg)'}}>
        <div style={{maxWidth:640,background:'var(--card)',border:'1px solid var(--border)',borderLeft:'4px solid var(--accent)',borderRadius:14,padding:'28px 32px',boxShadow:'0 18px 40px var(--shadow)',color:'var(--text)'}}>
          <div style={{fontSize:11,fontWeight:700,letterSpacing:'.12em',textTransform:'uppercase',color:'var(--accent-dark)',marginBottom:6}}>Crashed</div>
          <h2 style={{fontSize:22,fontWeight:600,marginBottom:8,letterSpacing:'-0.02em'}}>Unitra hit an unexpected error.</h2>
          <p style={{fontSize:13.5,color:'var(--text-muted)',lineHeight:1.65,marginBottom:14}}>Your last action triggered a runtime error. Your flow data is safe — it lives in localStorage. Try recovering first; if it persists, reload.</p>
          <div style={{padding:'10px 12px',background:'var(--meta-bg)',border:'1px solid var(--border-inner)',borderRadius:8,fontFamily:'JetBrains Mono,monospace',fontSize:11.5,color:'var(--text)',whiteSpace:'pre-wrap',wordBreak:'break-word',marginBottom:14}}>
            <strong style={{color:'var(--accent-dark)'}}>{e.name || 'Error'}:</strong> {e.message || String(e)}
            {stack && <div style={{marginTop:8,opacity:.7,fontSize:10.5,lineHeight:1.5}}>{stack}</div>}
          </div>
          <div style={{display:'flex',gap:10}}>
            <button onClick={this.reset} style={{padding:'8px 16px',borderRadius:8,border:'none',background:'var(--accent)',color:'#fff',fontWeight:600,fontSize:13,cursor:'pointer',fontFamily:'inherit'}}>Try again</button>
            <button onClick={this.reload} style={{padding:'8px 16px',borderRadius:8,border:'1px solid var(--border)',background:'var(--card)',color:'var(--text)',fontWeight:500,fontSize:13,cursor:'pointer',fontFamily:'inherit'}}>Reload app</button>
          </div>
        </div>
      </div>
    );
  }
}

ReactDOM.createRoot(document.getElementById('root')).render(
  <AppErrorBoundary><AppV2/></AppErrorBoundary>
);
