'use client';
import { useState } from 'react';
export default function Page() { const [fail, setFail] = useState(false); if (fail) throw new Error('connect db.internal'); return <main><p>Ready</p><button onClick={() => setFail(true)}>Fail</button></main>; }
