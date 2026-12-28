// The real program, through the server that `opspulse desk` starts.
export async function open(changed) {
  const send = async (path, body) => {
    const answer = await fetch(path, { method: "POST", headers: { "X-Desk": "1", "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });
    if (!answer.ok) throw new Error((await answer.json()).detail);
  };
  let last = null;
  async function look() {
    try {
      const answer = await fetch("api/state");
      if (!answer.ok) throw new Error(answer.status);
      changed((last = await answer.json()));
    } catch {
      changed({ ...(last ?? { total: 0, first: 0, orders: [], events: [], shipping: [], way: "opspulse", kills: 0 }), running: false, lost: true });
    }
    setTimeout(look, document.hidden ? 2000 : 350);
  }
  await look();
  return { do: (action) => send(`api/do/${action}`), pull: (orders) => send("api/pull", { orders }) };
}
