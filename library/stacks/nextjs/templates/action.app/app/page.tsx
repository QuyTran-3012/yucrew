import { save } from '../features/sample/actions';
export default async function Page() { const state = await save({ status: 'invalid' }, new FormData()); return <main><p>{state.status === 'unauthorized' ? 'Sign in' : state.status}</p><form action={async (form) => { 'use server'; await save({ status: 'invalid' }, form); }}><input name="density"/><button>Save</button></form></main>; }
