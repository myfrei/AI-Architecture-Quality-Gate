/** Isometric section of the gateway. All geometry is local to the sign-in screen. */
export function Gateway() {
  const opening =
    "M0 0V-101A104 104 0 0 1 208-101V0H161V-101A57 57 0 0 0 47-101V0Z";
  return (
    <svg
      className="gateway"
      viewBox="0 0 650 500"
      fill="none"
      aria-hidden="true"
    >
      <defs>
        <pattern
          id="section"
          width="5"
          height="5"
          patternUnits="userSpaceOnUse"
          patternTransform="rotate(32)"
        >
          <path d="M0 0V5" stroke="currentColor" strokeWidth="1.25" />
        </pattern>
        <g id="pin" stroke="#f4f8ff" strokeWidth="1.5" strokeLinejoin="round">
          <path d="M0-12 21 0 0 12 -21 0Z" fill="#4666e3" />
          <path d="M-21 0 0 12V34L-21 22Z" fill="#284dcc" />
          <path d="M0 12 21 0V22L0 34Z" fill="#1434a3" />
        </g>
      </defs>
      <g stroke="currentColor" strokeWidth="0.9" opacity=".38">
        <path d="M-70 232 433 522M-10 202 505 499M61 159 570 453M143 113 653 407M207 74 733 378M-.5 383 546 67M82 431 628 115M153 472 704 154M246 523 720 249M-76 339 416 55" />
        <path
          d="M76 175V349M571 76V318M166 64V367M492 49V351M346 142V451M257 70V437"
          strokeDasharray="4 6"
        />
        <path d="M67 180h18M76 171v18M561 122h20M571 112v20M483 71h18M492 62v18M157 92h18M166 83v18M337 432h18M346 423v18" />
      </g>
      <g stroke="currentColor" strokeLinejoin="round">
        <path d="M127 291 321 179 531 300 337 412Z" fill="#183ab1" />
        <path d="M127 291V299L337 420 531 308V300L337 412Z" fill="#153599" />
        <path d="M137 274 331 162 541 283 347 395Z" fill="#3457d7" />
        <path d="M137 274V282L347 403 541 291V283L347 395Z" fill="#2645b4" />
        <path
          d="M512 273 591 227 493 170 557 133M156 266 71 217 162 164"
          strokeDasharray="6 6"
        />
        <path d="M512 274 591 320 526 358M139 294 75 331 161 381" />
      </g>
      <g strokeWidth="1.6" strokeLinejoin="round">
        {[3, 2, 1, 0].map((i) => (
          <g
            key={i}
            transform={`matrix(.866 .5 0 1 ${166 + i * 43} ${274 - i * 24.83})`}
          >
            <path
              d={opening}
              transform="translate(22 -22)"
              stroke="currentColor"
              fill="#14359e"
            />
            <path
              d="M0-101A104 104 0 0 1 208-101V0L230-22V-123A104 104 0 0 0 22-123Z"
              fill="#6688f1"
              stroke="currentColor"
            />
            <path
              d="M47 0 69-22V-123L47-101Z"
              fill="#153090"
              stroke="currentColor"
            />
            <path
              d={opening}
              fill={i === 0 ? "#eff5ff" : "#2d50d7"}
              stroke="currentColor"
            />
            <path
              d={opening}
              fill="url(#section)"
              color={i === 0 ? "#879de5" : "#a8bdfb"}
            />
            <path
              d="M-8-101H11M197-101H216M104-213V-194"
              stroke={i === 0 ? "#3455ca" : "#eef4ff"}
            />
          </g>
        ))}
      </g>
      <g stroke="#ffbf6a" strokeWidth="3" strokeLinejoin="round">
        <path d="M119 418 210 365 172 343 305 266" />
        <path d="M290 266H305L298 279" />
        <path d="M436 190 527 137V84" strokeDasharray="5 6" />
        <circle cx="527" cy="84" r="5" fill="#ffbf6a" />
      </g>
      <use href="#pin" x="76" y="185" />
      <use href="#pin" x="570" y="94" />
      <use href="#pin" x="526" y="324" />
      <use href="#pin" x="119" y="391" />
      <g stroke="#f4f8ff" opacity=".8">
        <path d="m349 431 187-108M346 424l7 14M532 316l7 14" />
        <path d="M382 432 553 333" strokeDasharray="1 9" />
      </g>
    </svg>
  );
}
