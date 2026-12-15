export async function startApiBeforeWeb({ startApi, waitForApiReady, startWeb }) {
  const api = startApi();
  await waitForApiReady(api);
  const web = startWeb();
  return { api, web };
}
