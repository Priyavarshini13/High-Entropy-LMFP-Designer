import React, { useEffect, useState } from "react";
import {
  buildPrivateFileEndpointUrl,
  fetchAuthenticatedFileBlob,
  isProtectedBackendFileUrl,
} from "../api";

interface AuthenticatedImageProps {
  src?: string | null;
  alt: string;
  style?: React.CSSProperties;
  className?: string;
  title?: string;
  onClick?: () => void;
}

export const AuthenticatedImage: React.FC<AuthenticatedImageProps> = ({
  src,
  alt,
  style,
  className,
  title,
  onClick,
}) => {
  const [objectUrl, setObjectUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [authError, setAuthError] = useState<string | null>(null);

  const isProtected = isProtectedBackendFileUrl(src);
  const directSrc = !isProtected ? buildPrivateFileEndpointUrl(src) : null;

  useEffect(() => {
    if (!src || !isProtected) {
      setObjectUrl(null);
      setLoading(false);
      setAuthError(null);
      return;
    }

    const controller = new AbortController();
    let createdObjectUrl: string | null = null;
    let active = true;

    setLoading(true);
    setAuthError(null);
    setObjectUrl(null);

    fetchAuthenticatedFileBlob(src, controller.signal)
      .then((blob) => {
        if (!active) return;
        createdObjectUrl = URL.createObjectURL(blob);
        setObjectUrl(createdObjectUrl);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!active || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        const msg = err instanceof Error ? err.message : "Failed to load image";
        setAuthError(msg);
        setLoading(false);
      });

    return () => {
      active = false;
      controller.abort();
      if (createdObjectUrl) {
        URL.revokeObjectURL(createdObjectUrl);
      }
    };
  }, [src, isProtected]);

  if (!src) return null;

  if (authError) {
    return (
      <div
        className={className}
        style={{
          ...style,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: "8px",
          background: "#fef2f2",
          color: "#b91c1c",
          fontSize: "11px",
          textAlign: "center",
          borderRadius: "6px",
        }}
        title={authError}
      >
        🔒 {authError}
      </div>
    );
  }

  const finalSrc = isProtected ? objectUrl : directSrc;
  if (loading || !finalSrc) {
    return (
      <div
        className={className}
        style={{
          ...style,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          color: "#94a3b8",
          fontSize: "11px",
        }}
      >
        Loading image...
      </div>
    );
  }

  return (
    <img
      src={finalSrc}
      alt={alt}
      className={className}
      style={style}
      title={title}
      onClick={onClick}
    />
  );
};
