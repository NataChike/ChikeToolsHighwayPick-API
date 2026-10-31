-- Standard car access, direction and turn rules, optimized by travel duration.
-- Ferries are excluded to match the two land-road candidate graphs.
package.path = '/opt/?.lua;' .. package.path
local car = dofile('/opt/car.lua')
local function setup()
  local profile = car.setup()
  profile.properties.weight_name = 'duration'
  return profile
end
local function process_way(profile, way, result, relations)
  if way:get_value_by_key('route') == 'ferry' then return end
  return car.process_way(profile, way, result, relations)
end
return {
  setup = setup, process_way = process_way,
  process_node = car.process_node, process_turn = car.process_turn
}
