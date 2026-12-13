import { createRefreshController } from './refreshController';

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe('createRefreshController', () => {
  it('runs a refresh and clears the flag on success', async () => {
    const controller = createRefreshController();
    const seen: boolean[] = [];
    controller.subscribe((active) => seen.push(active));

    const result = await controller.run(async () => 'done');

    expect(result).toBe('done');
    expect(controller.active).toBe(false);
    expect(seen).toEqual([true, false]);
  });

  it('drops a duplicate refresh while one is in flight', async () => {
    const controller = createRefreshController();
    const gate = deferred<string>();
    let calls = 0;
    const task = async () => {
      calls += 1;
      return gate.promise;
    };

    const first = controller.run(task);
    const second = await controller.run(task);

    expect(second).toBeNull();
    gate.resolve('done');
    await expect(first).resolves.toBe('done');
    expect(calls).toBe(1);
    expect(controller.active).toBe(false);
  });

  it('clears the flag when the refresh fails', async () => {
    const controller = createRefreshController();
    const seen: boolean[] = [];
    controller.subscribe((active) => seen.push(active));

    await expect(
      controller.run(async () => {
        throw new Error('network down');
      }),
    ).rejects.toThrow('network down');
    expect(controller.active).toBe(false);
    expect(seen).toEqual([true, false]);
  });

  it('allows a new refresh after the previous one settles', async () => {
    const controller = createRefreshController();
    await controller.run(async () => 'one');
    await expect(controller.run(async () => 'two')).resolves.toBe('two');
  });

  it('stops notifying after unsubscribe', async () => {
    const controller = createRefreshController();
    const seen: boolean[] = [];
    const unsubscribe = controller.subscribe((active) => seen.push(active));
    unsubscribe();

    await controller.run(async () => 'done');

    expect(seen).toEqual([]);
    expect(controller.active).toBe(false);
  });
});
