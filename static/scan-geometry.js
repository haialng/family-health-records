// Camera coordinates and the scan preview share this perspective transform.
function polygonArea(points) {
  return Math.abs(points.reduce((sum, point, index) => {
    const next = points[(index + 1) % points.length];
    return sum + point.x * next.y - point.y * next.x;
  }, 0)) / 2;
}

function paperThreshold(histogram, count, intensitySum) {
  let backgroundCount = 0;
  let backgroundSum = 0;
  let bestScore = 0;
  let threshold = 0;
  for (let level = 0; level < 256; level++) {
    backgroundCount += histogram[level];
    backgroundSum += level * histogram[level];
    const foregroundCount = count - backgroundCount;
    if (!backgroundCount || !foregroundCount) continue;
    const difference = backgroundSum / backgroundCount - (intensitySum - backgroundSum) / foregroundCount;
    const score = backgroundCount * foregroundCount * difference ** 2;
    if (score > bestScore) {
      bestScore = score;
      threshold = level;
    }
  }
  return Math.max(100, threshold + 1);
}

export function detectPaper({ data, width, height }) {
  const size = width * height;
  if (width < 32 || height < 32) return null;
  const luminance = new Uint8Array(size);
  const histogram = new Uint32Array(256);
  let sum = 0;
  for (let i = 0; i < size; i++) {
    const offset = i * 4;
    const value = (54 * data[offset] + 183 * data[offset + 1] + 19 * data[offset + 2]) >> 8;
    luminance[i] = value;
    histogram[value]++;
    sum += value;
  }
  const threshold = paperThreshold(histogram, size, sum);
  const visited = new Uint8Array(size);
  const queue = new Int32Array(size);
  let best = null;
  for (let seed = 0; seed < size; seed++) {
    if (visited[seed] || luminance[seed] < threshold) continue;
    let tail = 1;
    visited[seed] = 1;
    queue[0] = seed;
    const corners = Array(4).fill(null);
    const extremes = [Infinity, -Infinity, -Infinity, Infinity];
    let touchesFrame = false;

    function enqueue(index) {
      if (!visited[index] && luminance[index] >= threshold) {
        visited[index] = 1;
        queue[tail++] = index;
      }
    }

    for (let head = 0; head < tail; head++) {
      const index = queue[head];
      const x = index % width;
      const y = (index - x) / width;
      const ascending = x + y;
      const descending = x - y;
      if (ascending < extremes[0]) { extremes[0] = ascending; corners[0] = { x, y }; }
      if (descending > extremes[1]) { extremes[1] = descending; corners[1] = { x, y }; }
      if (ascending > extremes[2]) { extremes[2] = ascending; corners[2] = { x, y }; }
      if (descending < extremes[3]) { extremes[3] = descending; corners[3] = { x, y }; }
      if (!x || !y || x === width - 1 || y === height - 1) touchesFrame = true;
      if (x > 0) enqueue(index - 1);
      if (x < width - 1) enqueue(index + 1);
      if (y > 0) enqueue(index - width);
      if (y < height - 1) enqueue(index + width);
    }
    if (touchesFrame || tail < size * 0.13 || (best && tail <= best.count)) continue;
    const area = polygonArea(corners);
    if (area < size * 0.16 || area > size * 0.91 || tail / area < 0.68 || tail / area > 1.22) continue;
    const edges = corners.map((point, i) => {
      const next = corners[(i + 1) % corners.length];
      return { x: next.x - point.x, y: next.y - point.y };
    });
    const rectangular = edges.every((edge, index) => {
      const next = edges[(index + 1) % edges.length];
      const length = Math.hypot(edge.x, edge.y);
      return length > Math.min(width, height) * 0.12 &&
        edge.x * next.y - edge.y * next.x > 0.25 * length * Math.hypot(next.x, next.y);
    });
    if (rectangular) best = { corners, count: tail };
  }
  if (!best) return null;
  const center = best.corners.reduce((sum, point) => ({x: sum.x + point.x / 4, y: sum.y + point.y / 4}), {x: 0, y: 0});
  // Include a slim margin to keep text at the edges of the sheet legible.
  return best.corners.map(point => ({
    x: Math.max(0, Math.min(1, (center.x + (point.x - center.x) * 1.035) / (width - 1))),
    y: Math.max(0, Math.min(1, (center.y + (point.y - center.y) * 1.035) / (height - 1))),
  }));
}

export function straightenPaper(image, output, points) {
  const sourceContext = image.getContext("2d", { willReadFrequently: true });
  const { width, height } = image;
  const [a, b, c, d] = points.map(({x, y}) => ({x: x * (width - 1), y: y * (height - 1)}));
  const distance = (p, q) => Math.hypot(p.x - q.x, p.y - q.y);
  const paperWidth = Math.max(distance(a, b), distance(c, d));
  const paperHeight = Math.max(distance(a, d), distance(b, c));
  const scale = Math.min(1, 1400 / Math.max(paperWidth, paperHeight));
  output.width = Math.max(2, Math.round(paperWidth * scale));
  output.height = Math.max(2, Math.round(paperHeight * scale));

  // Map each pixel of a rectangle to the original quadrilateral.
  const bx = b.x - c.x, dx = d.x - c.x;
  const by = b.y - c.y, dy = d.y - c.y;
  const x = a.x - b.x + c.x - d.x, y = a.y - b.y + c.y - d.y;
  const determinant = bx * dy - by * dx;
  if (Math.abs(determinant) < 1) return false;
  const g = (x * dy - y * dx) / determinant;
  const h = (bx * y - by * x) / determinant;
  const ax = b.x - a.x + g * b.x, cx = d.x - a.x + h * d.x;
  const ay = b.y - a.y + g * b.y, cy = d.y - a.y + h * d.y;
  const context = output.getContext("2d");
  const input = sourceContext.getImageData(0, 0, width, height).data;
  const result = context.createImageData(output.width, output.height);
  for (let row = 0; row < output.height; row++) {
    const v = row / (output.height - 1);
    for (let col = 0; col < output.width; col++) {
      const u = col / (output.width - 1);
      const denominator = g * u + h * v + 1;
      const sx = (ax * u + cx * v + a.x) / denominator;
      const sy = (ay * u + cy * v + a.y) / denominator;
      const ix = Math.max(0, Math.min(width - 1, Math.round(sx)));
      const iy = Math.max(0, Math.min(height - 1, Math.round(sy)));
      const src = (iy * width + ix) * 4;
      const dest = (row * output.width + col) * 4;
      result.data[dest] = input[src];
      result.data[dest + 1] = input[src + 1];
      result.data[dest + 2] = input[src + 2];
      result.data[dest + 3] = 255;
    }
  }
  context.putImageData(result, 0, 0);
  return true;
}
