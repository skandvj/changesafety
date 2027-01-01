const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function setState(root, name) {
  root.dataset.state = name;
}

function playPipeline(stage) {
  const add = stage.querySelector("[data-diff-add]");
  const nodes = [...stage.querySelectorAll("[data-node]")];
  const edges = [...stage.querySelectorAll("[data-edge]")];
  const jobs = [...stage.querySelectorAll("[data-job]")];
  let timers = [];

  const clear = () => {
    timers.forEach(clearTimeout);
    timers = [];
  };

  const rest = () => {
    setState(stage, "done");
    if (add) add.classList.add("show");
    nodes.forEach((n) => n.classList.add("lit"));
    edges.forEach((e) => e.classList.add("lit"));
    jobs.forEach((j) => j.classList.add("show"));
  };

  const reset = () => {
    setState(stage, "idle");
    if (add) add.classList.remove("show");
    nodes.forEach((n) => n.classList.remove("lit"));
    edges.forEach((e) => e.classList.remove("lit"));
    jobs.forEach((j) => j.classList.remove("show"));
  };

  const start = () => {
    clear();
    if (reduceMotion) {
      rest();
      return;
    }
    reset();
    setState(stage, "diff");
    timers.push(setTimeout(() => add && add.classList.add("show"), 280));
    timers.push(setTimeout(() => {
      setState(stage, "graph");
      const soil = stage.querySelector('[data-node="soil"]');
      if (soil) soil.classList.add("lit");
    }, 1100));
    timers.push(setTimeout(() => {
      const edge = stage.querySelector('[data-edge="soil-schedule"]');
      const node = stage.querySelector('[data-node="schedule"]');
      if (edge) edge.classList.add("lit");
      if (node) node.classList.add("lit");
    }, 1700));
    timers.push(setTimeout(() => {
      const edge = stage.querySelector('[data-edge="schedule-irrigation"]');
      const node = stage.querySelector('[data-node="irrigation"]');
      if (edge) edge.classList.add("lit");
      if (node) node.classList.add("lit");
    }, 2300));
    timers.push(setTimeout(() => {
      setState(stage, "plan");
      jobs.forEach((job, i) => {
        timers.push(setTimeout(() => job.classList.add("show"), i * 90));
      });
    }, 2900));
    timers.push(setTimeout(() => setState(stage, "done"), 3700));
  };

  const stop = () => {
    clear();
  };

  return { start, stop, rest };
}

function playCompare(root) {
  const items = [...root.querySelectorAll(".jobs li")];
  let timers = [];
  const clear = () => {
    timers.forEach(clearTimeout);
    timers = [];
  };
  const rest = () => {
    setState(root, "done");
    items.forEach((item) => item.classList.add("show"));
  };
  const start = () => {
    clear();
    if (reduceMotion) {
      rest();
      return;
    }
    setState(root, "run");
    items.forEach((item) => item.classList.remove("show"));
    items.forEach((item, i) => {
      timers.push(setTimeout(() => item.classList.add("show"), 80 + i * 70));
    });
    timers.push(setTimeout(() => setState(root, "done"), 80 + items.length * 70 + 200));
  };
  return { start, stop: clear, rest };
}

function bind(root, player) {
  if (reduceMotion) {
    player.rest();
    return;
  }
  player.rest();
  const io = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) player.start();
      else player.stop();
    });
  }, { threshold: 0.35 });
  io.observe(root);
}

const pipeline = document.querySelector('[data-motion="pipeline"]');
if (pipeline) bind(pipeline, playPipeline(pipeline));

const compare = document.querySelector('[data-motion="ci"]');
if (compare) bind(compare, playCompare(compare));
