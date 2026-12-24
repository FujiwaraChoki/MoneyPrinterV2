// The way of the paper through the press: a belt around cylinders, seen from the side.

const TAU = Math.PI * 2;
const turn = (z, y) => [-y, z];

/** Where a straight piece of paper leaves one cylinder and reaches the next one. */
function tangent(from, to) {
  const z = to.z - from.z, y = to.y - from.y;
  const length = Math.hypot(z, y);
  const along = [z / length, y / length];
  const sideways = turn(...along);
  const sine = (from.side * from.radius - to.side * to.radius) / length;
  const cosine = Math.sqrt(1 - sine * sine);
  const direction = [cosine * along[0] - sine * sideways[0], cosine * along[1] - sine * sideways[1]];
  return { normal: turn(...direction) };
}

const on = (circle, normal) => [
  circle.z + circle.side * circle.radius * normal[0],
  circle.y + circle.side * circle.radius * normal[1],
];

/**
 * Follows the paper around the cylinders. A cylinder with side 1 is behind the paper, one with
 * side -1 in front of it.
 * Returns the points as [z, y, normal z, normal y, distance], and the distance at which the
 * paper touches the middle of each cylinder.
 */
export function layPaper(circles, tail, step = 0.035) {
  const points = [];
  const contacts = [];
  let distance = 0;
  const add = (z, y, normal) => {
    const last = points[points.length - 1];
    if (last) distance += Math.hypot(z - last[0], y - last[1]);
    points.push([z, y, normal[0], normal[1], distance]);
  };
  let arriving = [1, 0];

  circles.forEach((circle, index) => {
    const next = circles[index + 1];
    const leaving = next ? tangent(circle, next).normal : [1, 0];
    const start = Math.atan2(arriving[1], arriving[0]);
    let sweep = Math.atan2(leaving[1], leaving[0]) - start;
    sweep -= TAU * Math.round(sweep / TAU);
    const count = Math.max(6, Math.ceil(Math.abs(sweep) * circle.radius / step));
    const before = distance;
    for (let i = 0; i <= count; i++) {
      const angle = start + sweep * i / count;
      const normal = [Math.cos(angle), Math.sin(angle)];
      add(...on(circle, normal), normal);
      if (i === 0) contacts[index] = distance;
    }
    contacts[index] = (Math.max(contacts[index], before) + distance) / 2;

    const [z, y] = on(circle, leaving);
    const [toZ, toY] = next ? on(next, leaving) : [z, y - tail];
    const pieces = Math.max(2, Math.ceil(Math.hypot(toZ - z, toY - y) / 0.12));
    for (let i = 1; i < pieces + (next ? 0 : 1); i++) {
      add(z + (toZ - z) * i / pieces, y + (toY - y) * i / pieces, leaving);
    }
    arriving = leaving;
  });
  return { points, contacts, length: distance };
}
