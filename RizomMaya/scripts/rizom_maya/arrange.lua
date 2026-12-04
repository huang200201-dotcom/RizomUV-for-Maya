-- All IDs pass through the imported mesh's face/corner maps before reaching Maya.
local M = {}

local function as_set(values)
    local set = {}
    for _, value in ipairs(values) do set[value] = true end
    return set
end

local function joined(values)
    return table.concat(values, ",")
end

local function face_islands()
    return ZomGet("Lib.Mesh.PolyIDToIslandIDs")
end

local function faces_of(id)
    return ZomGet("Lib.Mesh.Islands." .. id .. ".PolyIDs")
end

local GROUP_BEHAVIORS = {
    box = "Free",
    rigid = "LockedContent",
    strongbox = "LockedContent",
    locked_frame = "LockedFrame",
    stack = "Stack",
}

function M.restore_groups(q, task, mapped)
    local by_island = {}
    local has_groups = q.groups and next(q.groups) ~= nil
    local has_locks = q.locks and #q.locks > 0
    if not has_groups and not has_locks then return by_island end
    local map = face_islands()
    local locked_ids = has_locks and mapped(q.locks, map) or {}
    local locked_set = as_set(locked_ids)
    if has_groups then
        local modes = q.group_modes or {}
        for token, faces in pairs(q.groups) do
            local ids = mapped(faces, map)
            if #ids > 1 then
                local all_locked = #locked_ids > 0
                if all_locked then
                    for _, id in ipairs(ids) do
                        if not locked_set[id] then all_locked = false; break end
                    end
                end
                local behavior = all_locked and "Locked" or (GROUP_BEHAVIORS[modes[token]] or "Stack")
                local ok_def = pcall(task, "IslandGroups", {Mode="DefineGroup", NewName="Maya_"..token, IslandIDs=ids,
                                                            Properties={Pack={Behavior=behavior}}})
                if not ok_def then
                    local fallback = (modes[token] == "box") and "Free" or "Stack"
                    local ok_fb = pcall(task, "IslandGroups", {Mode="DefineGroup", NewName="Maya_"..token, IslandIDs=ids,
                                                               Properties={Pack={Behavior=fallback}}})
                    if not ok_fb then
                        task("IslandGroups", {Mode="DefineGroup", NewName="Maya_"..token, IslandIDs=ids})
                    end
                end
                for _, id in ipairs(ids) do by_island[id] = token end
            end
        end
    end
    if #locked_ids > 0 and _G.ZomIslandProperties then
        pcall(task, "IslandProperties", {IslandIDs=locked_ids, Properties={Pack={Locked=true}}})
    end
    return by_island
end

local function corner_faces(sizes)
    local result = {}
    for f, n in ipairs(sizes) do
        for _=1,n do result[#result+1] = f-1 end
    end
    return result
end

local function component_source(q, prim, refs, select_ids, mapped)
    local source, face_map = as_set(refs), face_islands()
    local ids = {}
    if prim == "Polygon" then
        for _, f in ipairs(q.polys) do
            if source[face_map[f+1]] then ids[#ids+1] = f end
        end
    elseif prim == "Edge" then
        for i=1,#q.edges,2 do
            if source[face_map[q.edges[i]+1]] then
                ids[#ids+1] = q.edges[i]; ids[#ids+1] = q.edges[i+1]
            end
        end
    else
        local sizes = ZomGet("Lib.Mesh.PolygonSizes")
        local faces = corner_faces(sizes)
        for _, corner in ipairs(q.corners) do
            if source[face_map[faces[corner+1]+1]] then ids[#ids+1]=corner end
        end
        ids = mapped(ids,ZomGet("Lib.Mesh.PolygonVertIDs"))
    end
    select_ids(prim,ids)
end

local function matching_faces(q, groups, refs, task, select_ids)
    -- 2022.1 exports the vertex selection. Propagate source vertex IDs as bit masks
    -- through the native bijection to recover exact faces, including adjacent selections.
    local sizes = ZomGet("Lib.Mesh.PolygonSizes")
    local polys, offsets, offset = ZomGet("Lib.Mesh.PolygonVertIDs"), {}, 0
    for f,n in ipairs(sizes) do offsets[f-1]=offset; offset=offset+n end
    local selected, sources, result = as_set(q.polys), as_set(refs), {}
    local function vertices(f)
        local ids={}
        for k=1,sizes[f+1] do ids[k]=polys[offsets[f]+k] end
        return ids
    end
    for _, members in ipairs(groups) do
        for _, source in ipairs(members) do
            if sources[source] then
                local source_faces, picks = faces_of(source), {}
                for _,f in ipairs(source_faces) do if selected[f] then picks[#picks+1]=f end end
                if #picks==#source_faces then
                    for _,id in ipairs(members) do for _,f in ipairs(faces_of(id)) do result[f]=true end end
                    break
                elseif #picks>0 then
                    local codes, ids, signatures = {}, {}, {}
                    for _,f in ipairs(picks) do
                        local signature={}
                        for _,v in ipairs(vertices(f)) do
                            if not codes[v] then ids[#ids+1]=v; codes[v]=#ids end
                            signature[#signature+1]=codes[v]
                        end
                        table.sort(signature); signatures[joined(signature)]=true
                    end
                    local decoded, bit={},1
                    select_ids("Island",members)
                    while bit<=#ids do
                        local tagged={}
                        for n,v in ipairs(ids) do
                            if math.floor(n/bit)%2==1 then tagged[#tagged+1]=v end
                        end
                        select_ids("Vertex",tagged)
                        task("IslandCopy",{PrimType="Vertex",WorkingSet="Visible&Selected",Mode="Selection",
                             AreaThreshold=q.similarity,Orientation=q.orientation,UseUncutTopology=q.topology=="Uncut"})
                        for _,v in ipairs(task("Save",{Data={}}).Data.SelectedVertIDs or {}) do
                            decoded[v]=(decoded[v] or 0)+bit
                        end
                        bit=bit*2
                    end
                    for _,id in ipairs(members) do
                        for _,f in ipairs(faces_of(id)) do
                            local signature={}
                            for _,v in ipairs(vertices(f)) do signature[#signature+1]=decoded[v] or 0 end
                            table.sort(signature)
                            if signatures[joined(signature)] then result[f]=true end
                        end
                    end
                end
            end
        end
    end
    local out={}
    for f in pairs(result) do out[#out+1]=f end
    table.sort(out)
    return "faces|"..joined(out)
end

function M.topo(q, islands, task, select_ids, mapped)
    local all = q.source_mode=="visible" or q.source_mode=="sources"
    if not all then select_ids("Island",islands) end
    local first = face_islands()[q.source_face+1]
    local refs = q.source_mode=="sources" and islands or {first}
    local selecting = q.mode=="topo_select"
    local prim = selecting and q.primitive or "Island"
    local args = {PrimType=prim=="Polygon" and "Island" or prim, WorkingSet=all and "Visible" or "Visible&Selected",
                  Mode=selecting and "Selection" or q.mode=="topo_update" and "Update" or "Stack",
                  AreaThreshold=q.similarity, Orientation=q.orientation, UseUncutTopology=q.topology=="Uncut"}
    if args.PrimType=="Island" then
        if q.source_mode~="auto" then args.ReferenceIslandIDs=refs end
    else
        component_source(q,prim,q.source_mode=="auto" and islands or refs,select_ids,mapped)
    end
    local data = task("IslandCopy",args)
    local groups, seeds, matched, members = {}, {}, {}, {}
    for _, ids in pairs(data.Similars or {}) do
        if #ids>1 then
            members[#members+1]=ids
            local faces = {}
            for _, id in ipairs(ids) do
                local f = faces_of(id)[1]
                if not matched[id] then seeds[#seeds+1]=f; matched[id]=true end
                faces[#faces+1]=f
            end
            table.sort(faces)
            groups[#groups+1]=joined(faces)
        end
    end
    if #groups==0 then return "nomatch" end
    if not selecting then
        return (q.mode=="topo_group" and "groups|" or "matched|")..table.concat(groups,";")
    end
    if prim=="Island" then return "islands|"..joined(seeds) end
    if prim=="Edge" then return "edges|"..joined(ZomGet("Lib.Mesh.SelectedPolyEdgeIDs")) end
    if prim=="Polygon" then
        return matching_faces(q,members,q.source_mode=="auto" and islands or refs,task,select_ids)
    end
    local exported = task("Save",{Data={}}).Data
    local selected = as_set(exported.SelectedVertIDs or {})
    local ids, seen = {}, {}
    for i,vertex in ipairs(exported.PolyUVWIDs) do
        if selected[vertex] and not seen[vertex] then
            ids[#ids+1]=i-1; seen[vertex]=true
        end
    end
    return "corners|"..joined(ids)
end

local function island_bounds(ids, axis)
    local data = ZomSave({Data={}}).Data
    local offsets, offset = {}, 0
    for f,n in ipairs(data.PolySizes) do offsets[f-1]=offset; offset=offset+n end
    local boxes = {}
    for _, id in ipairs(ids) do
        local lo, hi = math.huge,-math.huge
        for _,f in ipairs(faces_of(id)) do
            for k=1,data.PolySizes[f+1] do
                local vertex=data.PolyUVWIDs[offsets[f]+k]
                local value=data.CoordsUVW[vertex*3+axis]
                lo=math.min(lo,value); hi=math.max(hi,value)
            end
        end
        boxes[id]={lo,hi}
    end
    return boxes
end

local function distribute_groups(q, islands, group_for, task)
    local u=({dist_left=true,dist_u=true,dist_right=true,gap_h=true})[q.mode]
    local groups, by_key={},{}
    local boxes = island_bounds(islands,u and 1 or 2)
    for _,id in ipairs(islands) do
        local key=group_for[id] or id
        local g=by_key[key]
        if not g then
            g={ids={},lo=math.huge,hi=-math.huge}
            by_key[key]=g; groups[#groups+1]=g
        end
        g.ids[#g.ids+1]=id
        g.lo=math.min(g.lo,boxes[id][1]); g.hi=math.max(g.hi,boxes[id][2])
    end
    local gap=q.mode=="gap_h" or q.mode=="gap_v"
    if #groups < (gap and 2 or 3) then return end
    local high=q.mode=="dist_right" or q.mode=="dist_top"
    local low=gap or q.mode=="dist_left" or q.mode=="dist_bottom"
    for _,g in ipairs(groups) do g.anchor=low and g.lo or high and g.hi or (g.lo+g.hi)/2 end
    table.sort(groups,function(a,b) return a.anchor==b.anchor and a.ids[1]<b.ids[1] or a.anchor<b.anchor end)
    local first, last = groups[1],groups[#groups]
    local step=(last.anchor-first.anchor)/(#groups-1)
    if gap then
        if q.gap_mode=="Available" then
            local width=0
            for _,g in ipairs(groups) do width=width+g.hi-g.lo end
            step=(last.hi-first.lo-width)/(#groups-1)
        else step=q.gap_mode=="Pixel" and q.gap_px/q.resolution or q.gap_uv end
    end
    local pos=first.anchor
    for _,g in ipairs(groups) do
        local delta=pos-g.anchor
        if math.abs(delta)>1e-12 then
            task("Deform",{PrimType="Island",IDs=g.ids,WorkingSet="Visible",CenterMode="Matrix",
                           Transform={1,0,u and delta or 0, 0,1,u and 0 or delta, 0,0,1}})
        end
        pos=pos+step+(gap and (g.hi-g.lo) or 0)
    end
end

function M.deform(q, islands, verts, group_for, task, select_ids)
    local mode, op=q.mode,q.native
    local prim=q.as_islands and "Island" or q.primitive
    if mode:match("^grid") then prim="Polygon"
    elseif mode:match("^straight") or mode=="parallel" or mode:match("^island_") then prim="Edge"
    elseif mode:match("^sym_") then prim="Island" end
    local ids=prim=="Polygon" and q.polys or prim=="Edge" and q.edges or prim=="Island" and islands or verts
    local distributed=mode:match("^dist_") or mode:match("^gap_")
    if prim=="Island" and distributed then
        distribute_groups(q,islands,q.group_mode and group_for or {},task)
        return
    end
    select_ids(prim,ids)
    local args={PrimType=prim,WorkingSet=prim=="Island" and "Visible&Selected" or "Visible",
                CenterMode="BBox",Geometrical=op}
    if mode:match("^fit_") then
        args.GridSize={1/(q.fit_pixels and q.resolution or q.grid_u),1/(q.fit_pixels and q.resolution or q.grid_v),1}
        args.GridOffset={0,0,0}
        args.CenterMode=q.fit_multi and "MultiBBox" or "BBox"
    elseif mode:match("^flip_") then
        args.CenterMode=q.flip_space=="Multi" and "MultiBBox" or "BBox"
        if q.flip_space=="World" then args.AxisPosition=0
        elseif q.flip_space=="Tile" then args.AxisPosition=q.tile_axis end
    elseif mode:match("^gap_") and q.gap_mode~="Available" then
        args.IntervalSize=q.gap_mode=="Pixel" and q.gap_px/q.resolution or q.gap_uv
    elseif mode=="island_h" or mode=="island_v" then
        args.Rotation=mode=="island_v" and math.pi/2 or 0
    elseif mode:match("^sym_") then
        local normal={0,0,0}
        normal[({X=1,Y=2,Z=3})[q.sym_axis]]=1
        task("SymmetrySet",{Enabled=true,Normal=normal,Point={normal[1]*q.sym_origin,normal[2]*q.sym_origin,
                            normal[3]*q.sym_origin},Threshold=q.sym_tolerance})
    end
    task("Deform",args)
end

return M
