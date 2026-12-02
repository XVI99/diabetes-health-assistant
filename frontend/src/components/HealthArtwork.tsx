export default function HealthArtwork() {
  return (
    <div className="health-artwork" aria-hidden="true">
      <svg viewBox="0 0 580 350" fill="none">
        <defs>
          <linearGradient
            id="art-line"
            x1="60"
            y1="210"
            x2="510"
            y2="125"
            gradientUnits="userSpaceOnUse"
          >
            <stop stopColor="#54bda3" stopOpacity="0.1" />
            <stop offset="0.5" stopColor="#a1f3d4" />
            <stop offset="1" stopColor="#54bda3" stopOpacity="0.3" />
          </linearGradient>
          <linearGradient
            id="art-area"
            x1="0"
            y1="110"
            x2="0"
            y2="310"
            gradientUnits="userSpaceOnUse"
          >
            <stop stopColor="#6ad6b8" stopOpacity="0.2" />
            <stop offset="1" stopColor="#6ad6b8" stopOpacity="0" />
          </linearGradient>
        </defs>
        <circle cx="290" cy="175" r="155" stroke="#ffffff" strokeOpacity="0.05" />
        <circle
          cx="290"
          cy="175"
          r="114"
          stroke="#ffffff"
          strokeOpacity="0.07"
          strokeDasharray="3 9"
        />
        {[80, 130, 180, 230, 280].map((y) => (
          <path key={y} d={`M50 ${y}H530`} stroke="#ffffff" strokeOpacity="0.055" />
        ))}
        <path
          d="M55 228C110 228 110 205 150 205S195 246 230 197 265 128 300 148 347 205 380 154 417 105 450 129 475 157 525 105V310H55Z"
          fill="url(#art-area)"
        />
        <path
          d="M55 228C110 228 110 205 150 205S195 246 230 197 265 128 300 148 347 205 380 154 417 105 450 129 475 157 525 105"
          stroke="url(#art-line)"
          strokeWidth="3"
        />
        <circle cx="300" cy="148" r="15" fill="#93ebca" fillOpacity="0.12" />
        <circle cx="300" cy="148" r="5" fill="#bcfce3" />
        <g transform="translate(355 40)">
          <rect
            width="138"
            height="57"
            rx="13"
            fill="#173e38"
            stroke="#ffffff"
            strokeOpacity="0.1"
          />
          <circle cx="24" cy="28" r="12" fill="#2b5e4e" />
          <path d="m19 28 3 3 7-7" stroke="#a7efca" strokeWidth="2" />
          <path d="M47 23h63M47 34h39" stroke="#a7c9bc" strokeWidth="5" strokeLinecap="round" />
        </g>
        <g transform="translate(72 256)">
          <rect
            width="142"
            height="55"
            rx="13"
            fill="#173e38"
            stroke="#ffffff"
            strokeOpacity="0.1"
          />
          <path
            d="M20 36V23m9 13V17m9 19V27"
            stroke="#9ddfbd"
            strokeWidth="4"
            strokeLinecap="round"
          />
          <path d="M57 23h63M57 34h39" stroke="#a7c9bc" strokeWidth="5" strokeLinecap="round" />
        </g>
      </svg>
    </div>
  )
}
