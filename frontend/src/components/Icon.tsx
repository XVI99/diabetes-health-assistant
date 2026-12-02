const paths: Record<string, string[]> = {
  health: ['M3 12h4l3-8 4 16 3-8h4'],
  assessment: ['M9 5H6a2 2 0 0 0-2 2v13h16V7a2 2 0 0 0-2-2h-3', 'M9 3h6v4H9z', 'M8 12h8M8 16h5'],
  assistant: [
    'M21 11a8 8 0 0 1-8 8H7l-5 3 1-6a8 8 0 1 1 18-5Z',
    'm10 8 1 3 3 1-3 1-1 3-1-3-3-1 3-1 1-3Z',
  ],
  history: ['M4 5v5h5', 'M4.5 9a8 8 0 1 1 0 6', 'M12 7v5l3 2'],
  account: ['M20 21a8 8 0 0 0-16 0', 'M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z'],
  knowledge: ['M12 5C8 2 4 3 2 4v16c3-2 7-2 10 0 3-2 7-2 10 0V4c-2-1-6-2-10 1Z', 'M12 5v15'],
  analytics: ['M4 3v18h17', 'M8 16v-4M13 16V8M18 16V5'],
  operations: [
    'M12 8a4 4 0 1 1 0 8 4 4 0 0 1 0-8Z',
    'm9 3 1-2h4l1 2 3 2 2 .5 2 3-1.5 2v3L22 16l-2 3-2-.5-3 2-1 2h-4l-1-2-3-2-2 .5-2-3 1.5-2v-3L2 9l2-3 2 .5 3-2Z',
  ],
  logout: ['M9 4H4v16h5', 'M8 12h13m-4-4 4 4-4 4'],
  arrow: ['M5 12h14m-5-5 5 5-5 5'],
  chevron: ['m9 5 7 7-7 7'],
  shield: ['m12 2 9 4v6c0 5-6 8-9 10-3-2-9-5-9-10V6l9-4Z', 'm8 12 3 3 5-6'],
  records: ['M6 3h8l4 4v14H6z', 'M14 3v5h5M9 12h6M9 16h6'],
  sparkle: ['m12 2 3 7 7 3-7 3-3 7-3-7-7-3 7-3 3-7Z'],
}

export default function Icon({ name, size = 20 }: { name: string; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.65"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {(paths[name] ?? paths.records).map((path, index) => (
        <path d={path} key={index} />
      ))}
    </svg>
  )
}
