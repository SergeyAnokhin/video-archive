import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { useRetryingImage } from '../hooks/useRetryingImage'

// Load a loop a little before it scrolls into view. `scrollMargin`, not
// `rootMargin`: the grid scrolls inside its own container, which `rootMargin`
// does not reach. A browser without it loads the loop once it is visible.
const SCROLL_MARGIN = '300px'

interface LoopProps {
  src: string
  className?: string
  style?: CSSProperties
  onError: () => void
}

/** A muted MP4 loop that behaves like a GIF, except that it holds a player
 *  only while on screen: a folder can have hundreds of them, and browsers
 *  (phones above all) allow a limited number of players per page. */
function LoopingVideo({ src, className, style, onError }: LoopProps) {
  const ref = useRef<HTMLVideoElement>(null)
  const [onScreen, setOnScreen] = useState(false)

  useEffect(() => {
    const video = ref.current
    if (!video) return
    const observer = new IntersectionObserver((entries) => setOnScreen(entries[entries.length - 1].isIntersecting), {
      scrollMargin: SCROLL_MARGIN,
    })
    observer.observe(video)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const video = ref.current
    if (!video || !onScreen) return
    // Dropping `src` alone keeps the player; loading "nothing" releases it.
    return () => {
      video.removeAttribute('src')
      video.load()
    }
  }, [onScreen])

  return (
    <video
      ref={ref}
      src={onScreen ? src : undefined}
      className={className}
      style={style}
      autoPlay
      loop
      muted
      playsInline
      disablePictureInPicture
      aria-hidden="true"
      tabIndex={-1}
      onError={onError}
    />
  )
}

/** The animated preview of a file or folder: the MP4, else the GIF that a
 *  preview made by an older version still is, else `fallback`. */
export function AnimatedPreview({
  urls,
  className,
  style,
  fallback = null,
}: {
  /** `[mp4, gif]`, see `utils/previewUrl.ts`. */
  urls: [string, string]
  className?: string
  style?: CSSProperties
  fallback?: ReactNode
}) {
  const { src, index, failed, onError } = useRetryingImage(urls)
  if (failed) return <>{fallback}</>
  if (index === 0) return <LoopingVideo src={src} className={className} style={style} onError={onError} />
  return <img src={src} alt="" className={className} style={style} loading="lazy" onError={onError} />
}

/** An `<img>` that retries, then gives way to `fallback`. */
export function RetryingImage({ url, className, fallback = null }: { url: string; className?: string; fallback?: ReactNode }) {
  const { src, failed, onError } = useRetryingImage(url)
  if (failed) return <>{fallback}</>
  return <img src={src} alt="" className={className} loading="lazy" onError={onError} />
}
