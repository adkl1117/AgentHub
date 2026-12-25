% Uniform Euler-Bernoulli cantilever, first mode, evaluated in SI units.
p = jsondecode(fileread('input.json'));
if isfile('section.csv')
    geometry = readmatrix('section.csv');
    assert(isequal(size(geometry), [1 2]) && all(isfinite(geometry)) ...
        && all(geometry > 0), 'Expected one row: length_mm,area_mm2');
    p.length = geometry(1);
    p.area = geometry(2);
end
L = p.length * 1e-3;
massPerLength = p.density * p.area * 1e-6;
EI = p.young * 1e6 * p.inertia * 1e-12;
beta = fzero(@(x) cos(x) * cosh(x) + 1, [1 2]);
frequency = beta^2 / (2 * pi * L^2) * sqrt(EI / massPerLength);
mass = massPerLength * L;
assert(all(isfinite([frequency, mass])) && min(frequency, mass) > 0);
result = struct('version', version(), 'metrics', struct('frequency', frequency, 'mass', mass));
fid = fopen('result.json', 'w');
assert(fid >= 0);
fprintf(fid, '%s', jsonencode(result));
assert(fclose(fid) == 0);
