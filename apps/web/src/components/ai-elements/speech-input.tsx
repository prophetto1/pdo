"use client";

import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { cn } from "@/lib/cn";
import type { ComponentProps } from "react";
import { useCallback, useEffect, useRef, useState } from "react";

function PhosphorStopIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="currentColor"
      viewBox="0 0 256 256"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M200,40H56A16,16,0,0,0,40,56V200a16,16,0,0,0,16,16H200a16,16,0,0,0,16-16V56A16,16,0,0,0,200,40Zm0,160H56V56H200V200Z" />
    </svg>
  );
}

function PhosphorMicrophoneIcon({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      fill="currentColor"
      height="16"
      viewBox="0 0 256 256"
      width="16"
      xmlns="http://www.w3.org/2000/svg"
    >
      <path d="M128,180a52.06,52.06,0,0,0,52-52V64A52,52,0,0,0,76,64v64A52.06,52.06,0,0,0,128,180ZM100,64a28,28,0,0,1,56,0v64a28,28,0,0,1-56,0Zm40,155.22V240a12,12,0,0,1-24,0V219.22A92.14,92.14,0,0,1,36,128a12,12,0,0,1,24,0,68,68,0,0,0,136,0,12,12,0,0,1,24,0A92.14,92.14,0,0,1,140,219.22Z" />
    </svg>
  );
}

declare global {
  interface Window {
    webkitAudioContext?: typeof AudioContext;
  }
}

type SpeechInputMode = "media-recorder" | "none";

export type SpeechInputState = {
  audioSize?: number;
  elapsedMs?: number;
  level?: number;
  mode: SpeechInputMode;
  phase: "idle" | "recording" | "processing" | "unavailable";
};

export type SpeechInputProps = Omit<ComponentProps<typeof Button>, "onError"> & {
  onTranscriptionChange?: (text: string) => void;
  /**
   * Callback for when audio is recorded using MediaRecorder.
   * The callback receives an audio Blob that should be sent to a transcription service.
   * Return the transcribed text, which will be passed to onTranscriptionChange.
  */
  onAudioRecorded?: (audioBlob: Blob) => Promise<string>;
  audioDeviceId?: string;
  onError?: (error: Error) => void;
  onStateChange?: (state: SpeechInputState) => void;
  preferMediaRecorder?: boolean;
};

const detectSpeechInputMode = (_preferMediaRecorder = false): SpeechInputMode => {
  if (typeof window === "undefined") {
    return "none";
  }

  if ("MediaRecorder" in window && "mediaDevices" in navigator) {
    return "media-recorder";
  }

  return "none";
};

export const SpeechInput = ({
  audioDeviceId,
  className,
  disabled,
  onError,
  onStateChange,
  onTranscriptionChange,
  onAudioRecorded,
  preferMediaRecorder = false,
  ...props
}: SpeechInputProps) => {
  const [isListening, setIsListening] = useState(false);
  const [isProcessing, setIsProcessing] = useState(false);
  const [mode] = useState<SpeechInputMode>(() => detectSpeechInputMode(preferMediaRecorder));
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const analyserFrameRef = useRef<number | null>(null);
  const recordingStartedAtRef = useRef<number | null>(null);
  const audioDeviceIdRef = useRef<string | undefined>(audioDeviceId);
  const audioChunksRef = useRef<Blob[]>([]);
  const onTranscriptionChangeRef = useRef<
    SpeechInputProps["onTranscriptionChange"]
  >(onTranscriptionChange);
  const onAudioRecordedRef =
    useRef<SpeechInputProps["onAudioRecorded"]>(onAudioRecorded);
  const onErrorRef = useRef<SpeechInputProps["onError"]>(onError);
  const onStateChangeRef =
    useRef<SpeechInputProps["onStateChange"]>(onStateChange);

  // Keep refs in sync
  audioDeviceIdRef.current = audioDeviceId;
  onTranscriptionChangeRef.current = onTranscriptionChange;
  onAudioRecordedRef.current = onAudioRecorded;
  onErrorRef.current = onError;
  onStateChangeRef.current = onStateChange;

  const emitState = useCallback((state: Omit<SpeechInputState, "mode">) => {
    onStateChangeRef.current?.({ mode, ...state });
  }, [mode]);

  const stopAudioMeter = useCallback(() => {
    if (analyserFrameRef.current !== null) {
      window.cancelAnimationFrame(analyserFrameRef.current);
      analyserFrameRef.current = null;
    }
    void audioContextRef.current?.close();
    audioContextRef.current = null;
  }, []);

  const startAudioMeter = useCallback((stream: MediaStream) => {
    stopAudioMeter();
    try {
      const AudioContextConstructor = window.AudioContext ?? window.webkitAudioContext;
      if (!AudioContextConstructor) {
        emitState({ elapsedMs: 0, level: 0, phase: "recording" });
        return;
      }
      const audioContext = new AudioContextConstructor();
      const analyser = audioContext.createAnalyser();
      analyser.fftSize = 256;
      const source = audioContext.createMediaStreamSource(stream);
      source.connect(analyser);
      const samples = new Uint8Array(analyser.frequencyBinCount);
      audioContextRef.current = audioContext;

      const tick = () => {
        analyser.getByteTimeDomainData(samples);
        let total = 0;
        for (const sample of samples) {
          const normalized = (sample - 128) / 128;
          total += normalized * normalized;
        }
        const level = Math.min(1, Math.sqrt(total / samples.length) * 4);
        const startedAt = recordingStartedAtRef.current ?? performance.now();
        emitState({
          elapsedMs: performance.now() - startedAt,
          level,
          phase: "recording",
        });
        analyserFrameRef.current = window.requestAnimationFrame(tick);
      };

      tick();
    } catch {
      emitState({ elapsedMs: 0, level: 0, phase: "recording" });
    }
  }, [emitState, stopAudioMeter]);

  // Cleanup MediaRecorder and stream on unmount
  useEffect(
    () => () => {
      if (mediaRecorderRef.current?.state === "recording") {
        mediaRecorderRef.current.stop();
      }
      stopAudioMeter();
      if (streamRef.current) {
        for (const track of streamRef.current.getTracks()) {
          track.stop();
        }
      }
    },
    [stopAudioMeter]
  );

  // Start MediaRecorder recording
  const startMediaRecorder = useCallback(async () => {
    if (!onAudioRecordedRef.current) {
      return;
    }

    try {
      const audio: MediaTrackConstraints | boolean = audioDeviceIdRef.current
        ? { deviceId: { exact: audioDeviceIdRef.current } }
        : true;
      const stream = await navigator.mediaDevices.getUserMedia({ audio });
      streamRef.current = stream;
      const mediaRecorder = new MediaRecorder(stream);
      audioChunksRef.current = [];
      recordingStartedAtRef.current = performance.now();

      const handleDataAvailable = (event: BlobEvent) => {
        if (event.data.size > 0) {
          audioChunksRef.current.push(event.data);
        }
      };

      const handleStop = async () => {
        stopAudioMeter();
        for (const track of stream.getTracks()) {
          track.stop();
        }
        streamRef.current = null;
        const elapsedMs = recordingStartedAtRef.current
          ? performance.now() - recordingStartedAtRef.current
          : undefined;

        const audioBlob = new Blob(audioChunksRef.current, {
          type: mediaRecorder.mimeType || "audio/webm",
        });

        if (audioBlob.size > 0 && onAudioRecordedRef.current) {
          setIsProcessing(true);
          emitState({
            audioSize: audioBlob.size,
            elapsedMs,
            level: 0,
            phase: "processing",
          });
          try {
            const transcript = await onAudioRecordedRef.current(audioBlob);
            if (transcript) {
              onTranscriptionChangeRef.current?.(transcript);
            }
          } catch {
            // Error handling delegated to the onAudioRecorded caller
          } finally {
            setIsProcessing(false);
            recordingStartedAtRef.current = null;
            emitState({
              audioSize: audioBlob.size,
              elapsedMs,
              level: 0,
              phase: "idle",
            });
          }
        } else {
          recordingStartedAtRef.current = null;
          emitState({ audioSize: audioBlob.size, elapsedMs, level: 0, phase: "idle" });
        }
      };

      const handleError = () => {
        setIsListening(false);
        stopAudioMeter();
        emitState({ phase: "idle" });
        onErrorRef.current?.(new Error("Microphone recording failed."));
        for (const track of stream.getTracks()) {
          track.stop();
        }
        streamRef.current = null;
      };

      mediaRecorder.addEventListener("dataavailable", handleDataAvailable);
      mediaRecorder.addEventListener("stop", handleStop);
      mediaRecorder.addEventListener("error", handleError);

      mediaRecorderRef.current = mediaRecorder;
      mediaRecorder.start();
      setIsListening(true);
      startAudioMeter(stream);
    } catch (caughtError) {
      setIsListening(false);
      emitState({ phase: "idle" });
      onErrorRef.current?.(
        caughtError instanceof Error
          ? caughtError
          : new Error("Microphone permission or device selection failed.")
      );
    }
  }, [emitState, startAudioMeter, stopAudioMeter]);

  // Stop MediaRecorder recording
  const stopMediaRecorder = useCallback(() => {
    if (mediaRecorderRef.current?.state === "recording") {
      mediaRecorderRef.current.stop();
    }
    setIsListening(false);
  }, []);

  const toggleListening = useCallback(() => {
    if (mode === "media-recorder") {
      if (isListening) {
        stopMediaRecorder();
      } else {
        startMediaRecorder();
      }
    }
  }, [mode, isListening, startMediaRecorder, stopMediaRecorder]);

  // Determine if button should be disabled
  const isDisabled =
    mode === "none" ||
    (mode === "media-recorder" && !onAudioRecorded) ||
    isProcessing;

  useEffect(() => {
    emitState({ phase: mode === "none" ? "unavailable" : "idle" });
  }, [emitState, mode]);

  return (
    <div className="relative inline-flex items-center justify-center">
      {/* Animated pulse rings */}
      {isListening &&
        [0, 1, 2].map((index) => (
          <div
            className="absolute inset-0 animate-ping rounded-full border-2 border-red-400/30"
            key={index}
            style={{
              animationDelay: `${index * 0.3}s`,
              animationDuration: "2s",
            }}
          />
        ))}

      {/* Main record button */}
      <Button
        className={cn(
          "relative z-10 border-0 bg-transparent shadow-none transition-colors duration-200",
          isListening
            ? "text-destructive hover:bg-transparent hover:text-destructive"
            : "text-muted-foreground hover:bg-transparent hover:text-foreground",
          className
        )}
        disabled={disabled || isDisabled}
        onClick={toggleListening}
        {...props}
      >
        {isProcessing && <Spinner />}
        {!isProcessing && isListening && <PhosphorStopIcon className="size-4" />}
        {!(isProcessing || isListening) && <PhosphorMicrophoneIcon className="size-4" />}
      </Button>
    </div>
  );
}
