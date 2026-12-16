import { useState } from "react";
import type { ReactNode } from "react";
import clsx from "clsx";
import styles from "./styles.module.css";

/**
 * A screenshot with numbered callouts, and the same numbers in a list under it.
 *
 * Positions are percentages of the image, so the callouts stay on their control at any width.
 * `x`/`y` is the centre of the number. `box` ([left, top, width, height]) is the control it
 * points at; it is outlined while the callout is active. Pointing at a number or a list item,
 * focusing the item or tapping the number makes both active.
 *
 * The list is the text alternative to the callouts; the image keeps its own `alt` text.
 * Callouts name only what the image shows. Use them where a step needs the reader to find a
 * control, not to decorate a picture.
 *
 *   <Annotated src={signUp} alt="…" width={1280} height={2464} maxWidth={440}
 *     callouts={[{ x: 18.9, y: 65.5, box: [22, 64.3, 55, 12], text: "…" }]} />
 */

export interface Callout {
  x: number;
  y: number;
  box?: [left: number, top: number, width: number, height: number];
  text: ReactNode;
}

interface Props {
  src: string;
  alt: string;
  /** The image's size in pixels, so the page keeps its place while it loads. */
  width: number;
  height: number;
  /** The widest the image is drawn, in CSS pixels. Tall screenshots read better narrower. */
  maxWidth?: number;
  callouts: Callout[];
}

const pct = (n: number) => `${n}%`;

export default function Annotated({ src, alt, width, height, maxWidth, callouts }: Props) {
  const [active, setActive] = useState<number | null>(null);
  const on = (i: number) => () => setActive(i);
  const off = (i: number) => () => setActive((current) => (current === i ? null : current));

  return (
    <figure className={styles.figure}>
      <div className={styles.frame}>
        <div className={styles.stage} style={maxWidth ? { maxWidth } : undefined}>
          <img
            className={styles.image}
            src={src}
            alt={alt}
            width={width}
            height={height}
            loading="lazy"
            decoding="async"
          />
          {callouts.map((c, i) =>
            c.box ? (
              <span
                key={`box-${i}`}
                className={clsx(styles.box, active === i && styles.boxActive)}
                style={{ left: pct(c.box[0]), top: pct(c.box[1]), width: pct(c.box[2]), height: pct(c.box[3]) }}
                aria-hidden="true"
              />
            ) : null,
          )}
          {callouts.map((c, i) => (
            // The numbers repeat the list below, which is what assistive technology reads.
            <span
              key={`marker-${i}`}
              className={clsx(styles.marker, active === i && styles.markerActive)}
              style={{ left: pct(c.x), top: pct(c.y) }}
              aria-hidden="true"
              onPointerEnter={on(i)}
              onPointerLeave={off(i)}
              onClick={() => setActive((current) => (current === i ? null : i))}
            >
              {i + 1}
            </span>
          ))}
        </div>
      </div>
      <figcaption>
        <ol className={styles.list}>
          {callouts.map((c, i) => (
            // Focusable, so that keyboard users can light up each callout on the image.
            <li
              key={i}
              tabIndex={0}
              className={clsx(styles.item, active === i && styles.itemActive)}
              onPointerEnter={on(i)}
              onPointerLeave={off(i)}
              onFocus={on(i)}
              onBlur={off(i)}
            >
              <span className={styles.badge} aria-hidden="true">
                {i + 1}
              </span>
              <span className={styles.text}>{c.text}</span>
            </li>
          ))}
        </ol>
      </figcaption>
    </figure>
  );
}
