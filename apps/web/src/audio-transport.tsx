import {
  type ReactNode,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type KeyboardEvent,
  type Ref,
} from "react";
import { clock, seekOffset } from "./transport-time";

const rates = [0.75, 1, 1.25, 1.5, 2];

function transportState(audio?: HTMLAudioElement) {
  const duration =
    audio && Number.isFinite(audio.duration) && audio.duration > 0
      ? audio.duration
      : 0;
  return {
    duration,
    position: duration && audio ? Math.min(audio.currentTime, duration) : 0,
    playing: !!audio && !audio.paused && !audio.ended,
    muted: audio?.muted ?? false,
    volume: Math.round((audio?.volume ?? 1) * 100),
    rate: audio?.playbackRate ?? 1,
    failed: !!audio?.error,
  };
}

function Rail({
  value,
  max,
  volume = false,
  children,
}: {
  value: number;
  max: number;
  volume?: boolean;
  children: ReactNode;
}) {
  return (
    <div className={volume ? "listen-rail listen-volume" : "listen-rail"}>
      <progress aria-hidden="true" value={value} max={max} />
      {children}
    </div>
  );
}

export type SeekAudio = (seconds: number) => void;

export function AudioTransport({
  src,
  jump,
}: {
  src: string;
  jump: Ref<SeekAudio>;
}) {
  const audio = useRef<HTMLAudioElement>(null);
  const pending = useRef<number | null>(null);
  const [state, setState] = useState(transportState);

  useImperativeHandle(
    jump,
    () => (seconds: number) => {
      const player = audio.current;
      if (
        player &&
        player.readyState >= 1 &&
        Number.isFinite(player.duration)
      ) {
        pending.current = null;
        player.currentTime = Math.min(seconds, player.duration);
        setState(transportState(player));
      } else {
        pending.current = seconds;
      }
    },
    [],
  );
  const [problem, setProblem] = useState("");
  const [canSetVolume, setCanSetVolume] = useState(false);
  useEffect(() => {
    const player = audio.current;
    if (!player) return;
    // Probe before playback; some mobile browsers ignore programmatic volume changes.
    try {
      const initial = player.volume;
      const probe = initial === 0.5 ? 1 : 0.5;
      player.volume = probe;
      const supported = player.volume === probe;
      if (supported) player.volume = initial;
      setCanSetVolume(supported);
    } catch {
      setCanSetVolume(false);
    }
  }, []);
  const playAttempt = useRef(0);
  const position = clock(state.position);
  const duration = state.duration ? clock(state.duration) : "—:—";

  function sync(player: HTMLAudioElement) {
    setState(transportState(player));
  }

  async function toggle() {
    const player = audio.current;
    if (!player) return;
    const attempt = ++playAttempt.current;
    if (!player.paused && !player.ended) {
      player.pause();
      sync(player);
      return;
    }
    setProblem("");
    try {
      const playing = player.play();
      sync(player);
      await playing;
    } catch (error) {
      if (player !== audio.current || attempt !== playAttempt.current) return;
      if (!(error instanceof DOMException && error.name === "AbortError")) {
        setProblem("無法開始播放。請確認音訊可讀後再試。");
      }
      sync(player);
    }
  }

  function seek(seconds: number) {
    const player = audio.current;
    if (!player || !state.duration) return;
    player.currentTime = Math.max(0, Math.min(seconds, state.duration));
    sync(player);
  }

  function seekByKey(event: KeyboardEvent<HTMLInputElement>) {
    const offset = seekOffset(event.key);
    if (offset === undefined) return;
    event.preventDefault();
    seek((audio.current?.currentTime ?? 0) + offset);
  }

  return (
    <section className="listen-deck" aria-label="單集播放器">
      <audio
        ref={audio}
        src={src}
        preload="metadata"
        onLoadedMetadata={({ currentTarget }) => {
          if (
            pending.current !== null &&
            Number.isFinite(currentTarget.duration)
          ) {
            currentTarget.currentTime = Math.min(
              pending.current,
              currentTarget.duration,
            );
            pending.current = null;
          }
          sync(currentTarget);
        }}
        onDurationChange={({ currentTarget }) => sync(currentTarget)}
        onTimeUpdate={({ currentTarget }) => sync(currentTarget)}
        onPlay={({ currentTarget }) => sync(currentTarget)}
        onPause={({ currentTarget }) => sync(currentTarget)}
        onEnded={({ currentTarget }) => sync(currentTarget)}
        onVolumeChange={({ currentTarget }) => sync(currentTarget)}
        onRateChange={({ currentTarget }) => sync(currentTarget)}
        onError={({ currentTarget }) => {
          setProblem("無法載入音訊。請重新整理後再試。");
          sync(currentTarget);
        }}
      />
      <div className="listen-controls">
        <button
          className="btn btn-circle listen-play"
          type="button"
          aria-label={state.playing ? "暫停" : "播放"}
          disabled={state.failed}
          onClick={() => void toggle()}
        >
          <svg
            viewBox="0 0 24 24"
            width="24"
            height="24"
            fill="currentColor"
            aria-hidden="true"
          >
            {state.playing ? (
              <path d="M7 5h3.5v14H7zm6.5 0H17v14h-3.5z" />
            ) : (
              <path d="M8 4.5v15l12-7.5z" />
            )}
          </svg>
        </button>
        <div className="listen-position">
          <div className="listen-times text-sm tabular-nums" aria-hidden="true">
            <span>{position}</span>
            <span>{duration}</span>
          </div>
          <Rail value={state.position} max={state.duration || 1}>
            <input
              className="range range-accent listen-range"
              type="range"
              aria-label="播放位置"
              aria-valuetext={`${position}，總長 ${duration}`}
              min={0}
              max={state.duration || 1}
              step="any"
              value={state.position}
              disabled={!state.duration || state.failed}
              onChange={(event) => seek(event.currentTarget.valueAsNumber)}
              onKeyDown={seekByKey}
            />
          </Rail>
        </div>
        <div className="listen-options">
          <select
            className="select listen-rate"
            aria-label="播放速度"
            value={state.rate}
            disabled={state.failed}
            onChange={(event) => {
              const player = audio.current;
              if (player) {
                player.playbackRate = Number(event.currentTarget.value);
                sync(player);
              }
            }}
          >
            {rates.map((rate) => (
              <option key={rate} value={rate}>
                {rate}×
              </option>
            ))}
          </select>
          <button
            className="btn btn-ghost btn-square listen-mute"
            type="button"
            aria-label="靜音"
            aria-pressed={state.muted}
            disabled={state.failed}
            onClick={() => {
              const player = audio.current;
              if (player) {
                player.muted = !player.muted;
                sync(player);
              }
            }}
          >
            <svg
              viewBox="0 0 24 24"
              width="19"
              height="19"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.6"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M3 9v6h4l5 4V5L7 9z" />
              {state.muted || state.volume === 0 ? (
                <path d="m16 10 5 5m0-5-5 5" />
              ) : (
                <path d="M15 9a4 4 0 0 1 0 6m2-8a7 7 0 0 1 0 10" />
              )}
            </svg>
          </button>
          {canSetVolume ? (
            <Rail value={state.volume} max={100} volume>
              <input
                className="range range-primary listen-range"
                type="range"
                aria-label="音量"
                aria-valuetext={`${state.volume}%`}
                min={0}
                max={100}
                step={5}
                value={state.volume}
                disabled={state.failed}
                onChange={(event) => {
                  const player = audio.current;
                  if (player) {
                    const requested = event.currentTarget.valueAsNumber / 100;
                    player.volume = requested;
                    if (requested > 0 && player.volume === requested)
                      player.muted = false;
                    sync(player);
                  }
                }}
              />
            </Rail>
          ) : (
            <span className="listen-system-volume">使用裝置音量</span>
          )}
        </div>
      </div>
      {problem && (
        <p className="listen-problem" role="alert">
          {problem}
        </p>
      )}
    </section>
  );
}
